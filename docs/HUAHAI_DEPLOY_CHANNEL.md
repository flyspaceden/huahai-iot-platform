# Permanent deployment dispatcher — local candidate only

No accounts, keys, sudoers, sshd rules, security groups or cloud services are
created by these files. Existing certificate delivery is separate and unchanged.

V1 transport command is exactly `huahai-deploy-v1`, with stdin JSON
`{"action_id":"server-approved-id"}` and EOF. No arguments, paths, artifact hashes
or environment are accepted from the transport principal. Input is at most 4096
bytes and must finish within ten seconds. No upload/stage operation exists.

The independently administered `/etc/huahai-deploy/approved-actions.json` has
`version: 1` and `actions` mapping opaque IDs to objects with exactly:
`argv`, `files`, `read_only`, `timeout`, `codes`, `hash_fields`, `boolean_fields`.
`argv` begins with the fixed platform Python, `-I`, `-B`, and an absolute script
in `files`. `files` maps every reviewed script/import/config dependency to its
independently approved SHA256. Registry authors must include the complete code
dependency closure, fixed incident/proof arguments and resource boundaries.
Approval of arbitrary scripts is arbitrary root access: the website transport
key MUST NOT be able to edit this registry or approve new hashes.

Both `/etc/huahai-deploy` and `/var/lib/huahai-deploy` are existing root-private
directories; registry and journals are root-private regular files. No mkdir is
performed by the dispatcher. Interpreter symlink chains are specially validated;
approved artifacts do not permit symlinks. Sudoers must grant NOSETENV only the
exact `/usr/bin/python3 -I -S -B /etc/huahai-deploy/huahai_deploy_dispatcher.py`
argv in the entry script, with no extra args and no caller-custom environment.
The stdlib-only dispatcher uses distro Python with site initialization disabled,
so application venv `.pth` files cannot execute before dispatcher trust checks.
Only independently approved action argv uses the application venv with `-I -B`.
ForceCommand and key/sshd restrictions must additionally disable shell, PTY,
forwarding, user RC, agent/X11 forwarding and file-transfer subsystems.

Mutable IDs are one-shot permanently, even if the registry later changes.
An exclusive, fsynced started journal precedes launch; interruption, output
schema failure or timeout never permits automatic replay. A new independently
approved recovery ID is required. Dispatcher executions serialize on one lock;
other release tools must respect the same deployment ownership. Read-only IDs
may repeat only when the trusted registry explicitly marks them read-only.

Child stdin is closed, environment sanitized, stderr discarded, stdout capped
at 8192 bytes and parsed as exactly `status` plus required aggregate SHA fields
and registry-declared boolean fields (actual JSON booleans, never numeric/string
coercion). All result field names are unique and disjoint. This permits approved
helpers to return `services_started: false` or `real_device_verified: false`
without exposing free-form content.
Codes must be enumerated in the approved registry. Do not approve secret-bearing
fields. Failure returns only `REQUIRES_ATTENTION`, never exception/log contents.
Timeout kills the process group; services launched through systemd may outlive
the process. This is NOT rollback, and requires inspection, not retry.
SSH disconnect/SIGHUP may interrupt execution; no promise is made that jobs
survive disconnects. A started mutable action remains non-replayable even when
its finished record is absent. Inspect through an independently approved status
action and authorize separate recovery, never automatically retry.

Before cloud installation: independent review, real root/symlink/permissions
tests, actual SSH forbidden-command/PTTY/forwarding/SFTP tests, registry write
denial, revocation, journal crash/timeout tests and one approved harmless action.
Unit tests are not proof of cloud authorization or a functioning permanent link.
