import { useId, useState, type ChangeEvent, type ComponentPropsWithRef, type ReactNode } from 'react'
import { cx } from './cx'
import { Truncate } from './Truncate'

/** stack：标签在上（默认）；inline：宽度够时标签在左，窄时自动上置。 */
export type FieldLayout = 'stack' | 'inline'

interface FieldChrome {
  /** 标签文字：不换行，超长省略并提供 title 全文。 */
  label: string
  /** 字段下方的说明文字（可换行）。 */
  hint?: ReactNode
  /** 校验错误文字；有值时输入框标红并 aria-invalid。 */
  error?: ReactNode
  layout?: FieldLayout
  /** 外层容器的 className（输入框本身用 className）。 */
  fieldClassName?: string
}

function useFieldIds(id: string | undefined) {
  const auto = useId()
  const base = id ?? `ds-${auto.replace(/:/g, '')}`
  return { id: base, labelId: `${base}-label`, hintId: `${base}-hint`, errorId: `${base}-error`, unitId: `${base}-unit` }
}

/** 说明/错误是否需要显示（false、空字符串都视为没有）。 */
function shown(node: ReactNode): boolean {
  return node != null && node !== false && node !== ''
}

/** 合并说明编号：调用方传入的 aria-describedby 在前，字段自己的单位/说明/错误在后，去重。 */
function describedBy(...ids: Array<string | false | null | undefined>) {
  const value = [...new Set(ids.filter((id): id is string => Boolean(id)).flatMap(id => id.split(/\s+/)).filter(Boolean))].join(' ')
  return value || undefined
}

export interface FormRowProps {
  label: string
  /** 对应输入控件的 id，点击标签即聚焦控件。 */
  htmlFor?: string
  labelId?: string
  hint?: ReactNode
  hintId?: string
  error?: ReactNode
  errorId?: string
  required?: boolean
  layout?: FieldLayout
  className?: string
  children: ReactNode
}

/** 表单行：标签 + 控件 + 说明/错误。任意控件都可以放进来。 */
export function FormRow({ label, htmlFor, labelId, hint, hintId, error, errorId, required, layout = 'stack', className, children }: FormRowProps) {
  return (
    <div className={cx('ds-field', layout === 'inline' && 'ds-field--inline', className)}>
      <div className="ds-field__grid">
        <label className="ds-label" htmlFor={htmlFor} id={labelId}>
          <Truncate text={label} />
          {required && <span className="ds-required" aria-hidden="true">*</span>}
        </label>
        <div className="ds-field__control">
          {children}
          {shown(hint) && <p className="ds-hint" id={hintId}>{hint}</p>}
          {shown(error) && <p className="ds-error" id={errorId}>{error}</p>}
        </div>
      </div>
    </div>
  )
}

export interface TextFieldProps extends FieldChrome, Omit<ComponentPropsWithRef<'input'>, 'size'> {}

/** 单行文字输入。 */
export function TextField({ label, hint, error, layout, fieldClassName, id, className, required, type = 'text', ...rest }: TextFieldProps) {
  const ids = useFieldIds(id)
  return (
    <FormRow label={label} htmlFor={ids.id} labelId={ids.labelId} hint={hint} hintId={ids.hintId} error={error} errorId={ids.errorId} required={required} layout={layout} className={fieldClassName}>
      <input
        {...rest}
        id={ids.id}
        type={type}
        required={required}
        className={cx('ds-control', 'ds-input', className)}
        aria-invalid={shown(error) || undefined}
        aria-describedby={describedBy(rest['aria-describedby'], shown(hint) && ids.hintId, shown(error) && ids.errorId)}
      />
    </FormRow>
  )
}

export interface NumberFieldProps extends FieldChrome, Omit<ComponentPropsWithRef<'input'>, 'size' | 'type'> {
  /** 单位后缀，例如 mg/L、℃。 */
  unit?: string
}

/**
 * 数字输入：用文本框 + 数字键盘（inputMode=decimal），避免浏览器数字框滚轮误改值。
 * 值仍是字符串，由调用方解析。
 */
export function NumberField({ label, hint, error, layout, fieldClassName, id, className, required, unit, inputMode = 'decimal', ...rest }: NumberFieldProps) {
  const ids = useFieldIds(id)
  return (
    <FormRow label={label} htmlFor={ids.id} labelId={ids.labelId} hint={hint} hintId={ids.hintId} error={error} errorId={ids.errorId} required={required} layout={layout} className={fieldClassName}>
      <div className={cx('ds-input-group', unit && 'ds-input-group--unit')}>
        <input
          {...rest}
          id={ids.id}
          type="text"
          inputMode={inputMode}
          required={required}
          className={cx('ds-control', 'ds-input', 'ds-num', className)}
          aria-invalid={shown(error) || undefined}
          aria-describedby={describedBy(rest['aria-describedby'], Boolean(unit) && ids.unitId, shown(hint) && ids.hintId, shown(error) && ids.errorId)}
        />
        {unit && <span className="ds-unit" id={ids.unitId}>{unit}</span>}
      </div>
    </FormRow>
  )
}

export interface SelectOption {
  value: string
  label: string
  disabled?: boolean
}

export interface SelectProps extends FieldChrome, Omit<ComponentPropsWithRef<'select'>, 'size' | 'multiple' | 'value' | 'defaultValue' | 'children'> {
  options: SelectOption[]
  value?: string
  defaultValue?: string
  /** 未选择时显示的提示项（值为空字符串）。 */
  placeholder?: string
}

/** 下拉选择：选中项过长时省略，title 显示当前选中项全文。 */
export function Select({ label, hint, error, layout, fieldClassName, id, className, required, options, value, defaultValue, placeholder, onChange, ...rest }: SelectProps) {
  const ids = useFieldIds(id)
  const [uncontrolled, setUncontrolled] = useState(defaultValue ?? (placeholder != null ? '' : options[0]?.value ?? ''))
  const current = value ?? uncontrolled
  const currentLabel = options.find(option => option.value === current)?.label ?? (current === '' ? placeholder : undefined)
  const handleChange = (event: ChangeEvent<HTMLSelectElement>) => {
    if (value === undefined) setUncontrolled(event.target.value)
    onChange?.(event)
  }
  return (
    <FormRow label={label} htmlFor={ids.id} labelId={ids.labelId} hint={hint} hintId={ids.hintId} error={error} errorId={ids.errorId} required={required} layout={layout} className={fieldClassName}>
      <div className="ds-select">
        <select
          {...rest}
          id={ids.id}
          required={required}
          className={cx('ds-control', 'ds-select__control', className)}
          value={value}
          defaultValue={value === undefined ? uncontrolled : undefined}
          onChange={handleChange}
          title={currentLabel || undefined}
          aria-invalid={shown(error) || undefined}
          aria-describedby={describedBy(rest['aria-describedby'], shown(hint) && ids.hintId, shown(error) && ids.errorId)}
        >
          {placeholder != null && <option value="" disabled={required}>{placeholder}</option>}
          {options.map(option => <option key={option.value} value={option.value} disabled={option.disabled}>{option.label}</option>)}
        </select>
      </div>
    </FormRow>
  )
}

export interface TextareaProps extends FieldChrome, ComponentPropsWithRef<'textarea'> {}

/** 多行文字输入：内容可换行，高度可手动拉伸。 */
export function Textarea({ label, hint, error, layout, fieldClassName, id, className, required, rows = 3, ...rest }: TextareaProps) {
  const ids = useFieldIds(id)
  return (
    <FormRow label={label} htmlFor={ids.id} labelId={ids.labelId} hint={hint} hintId={ids.hintId} error={error} errorId={ids.errorId} required={required} layout={layout} className={fieldClassName}>
      <textarea
        {...rest}
        id={ids.id}
        rows={rows}
        required={required}
        className={cx('ds-control', 'ds-textarea', className)}
        aria-invalid={shown(error) || undefined}
        aria-describedby={describedBy(rest['aria-describedby'], shown(hint) && ids.hintId, shown(error) && ids.errorId)}
      />
    </FormRow>
  )
}

export interface CheckboxProps extends Omit<ComponentPropsWithRef<'input'>, 'type' | 'size'> {
  label: string
  hint?: ReactNode
  fieldClassName?: string
}

/** 复选框：整行文字可点；标签过长时多行换行（不省略），复选框与第一行对齐。 */
export function Checkbox({ label, hint, fieldClassName, id, className, ...rest }: CheckboxProps) {
  const ids = useFieldIds(id)
  return (
    <div className={cx('ds-check-field', fieldClassName)}>
      <label className="ds-check" htmlFor={ids.id}>
        <input {...rest} id={ids.id} type="checkbox" className={cx('ds-check__input', className)} aria-describedby={describedBy(rest['aria-describedby'], shown(hint) && ids.hintId)} />
        <span className="ds-check__label">{label}</span>
      </label>
      {shown(hint) && <p className="ds-hint" id={ids.hintId}>{hint}</p>}
    </div>
  )
}

export interface SwitchProps extends Omit<ComponentPropsWithRef<'button'>, 'onChange' | 'children' | 'role' | 'type'> {
  label: string
  checked: boolean
  onChange: (checked: boolean) => void
  hint?: ReactNode
  fieldClassName?: string
  /** 标签与开关之间的附加内容（如“已调整”标记、恢复链接）。 */
  aside?: ReactNode
}

/** 开关：button[role=switch]，点标签或开关本身都能切换，状态由 aria-checked 表达。 */
export function Switch({ label, checked, onChange, hint, fieldClassName, aside, id, className, disabled, onClick, ...rest }: SwitchProps) {
  const ids = useFieldIds(id)
  return (
    <div className={cx('ds-switch-field', fieldClassName)}>
      <div className="ds-switch-row">
        <label className="ds-label" htmlFor={ids.id} id={ids.labelId}><Truncate text={label} /></label>
        {aside != null && aside !== false && <span className="ds-switch-aside">{aside}</span>}
        <button
          {...rest}
          id={ids.id}
          type="button"
          role="switch"
          aria-checked={checked}
          aria-labelledby={ids.labelId}
          aria-describedby={describedBy(rest['aria-describedby'], shown(hint) && ids.hintId)}
          disabled={disabled}
          className={cx('ds-switch', className)}
          onClick={event => {
            onClick?.(event)
            if (!event.defaultPrevented) onChange(!checked)
          }}
        >
          <span className="ds-switch__thumb" aria-hidden="true" />
        </button>
      </div>
      {shown(hint) && <p className="ds-hint" id={ids.hintId}>{hint}</p>}
    </div>
  )
}
