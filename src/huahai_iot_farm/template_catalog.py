"""平台共享模板沿用可信IAM平台身份；公司端保持只读。"""

from psycopg.types.json import Jsonb

from .repository import digest, fail, items


def require_platform(tx):
    row = tx.one(
        "SELECT current_setting('farm.platform_super_admin',true)='true'"
        " AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AS allowed"
    )
    if not row or row["allowed"] is not True:
        fail("SCOPE_FORBIDDEN", "仅平台管理员可维护共享模板", 403)


def catalog(tx):
    require_platform(tx)
    return items(
        tx.page(
            "SELECT * FROM farm.form_templates WHERE organization_id IS NULL ORDER BY template_id",
            id_key="template_id",
        )
    )


def create(tx, body):
    require_platform(tx)

    def save():
        if body.species_id and not tx.one(
            "SELECT 1 FROM farm.species WHERE species_id=%s AND organization_id IS NULL", (body.species_id,)
        ):
            fail("VALIDATION_FAILED", "共享模板只能关联平台共享物种", 422)
        return tx.insert(
            "form_templates", {**body.model_dump(exclude={"client_command_id"}), "organization_id": None}
        )

    return tx.command("platform:templates:create", body, save, identity=True)


def versions(tx, template_id):
    require_platform(tx)
    return items(
        tx.page(
            "SELECT * FROM farm.form_template_versions WHERE template_id=%s"
            " AND organization_id IS NULL ORDER BY version DESC",
            (template_id,),
            id_key="template_id",
        )
    )


def publish(tx, template_id, body):
    require_platform(tx)

    def save():
        template = tx.one(
            "UPDATE farm.form_templates SET current_version=current_version+1 WHERE organization_id IS NULL"
            " AND template_id=%s AND current_version=%s RETURNING *",
            (template_id, body.expected_version),
        )
        if not template:
            fail("VERSION_CONFLICT", "共享模板版本已变化或模板不存在", 409)
        fields = [field.model_dump() for field in body.fields]
        content = {
            "sections": body.sections,
            "fields": fields,
            "required_attachments": body.required_attachments,
        }
        return tx.insert(
            "form_template_versions",
            {
                "template_id": template_id,
                "organization_id": None,
                "version": template["current_version"],
                **{
                    key: Jsonb(value) if key != "required_attachments" else value
                    for key, value in content.items()
                },
                "created_by": tx.actor,
                "content_hash": digest(content),
            },
        )

    return tx.command("platform:templates:publish:" + str(template_id), body, save, identity=True)
