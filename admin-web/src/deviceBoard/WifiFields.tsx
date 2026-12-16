// WiFi 名称和密码两个输入框（装 ED2、改 WiFi 共用）。
// 密码框不用 type="password"：浏览器会把保存的后台登录密码自动填进来，也会提示保存，所以只用样式遮住。
import { useId, useState } from 'react'
import { Button, FormRow, TextField } from '../design'
import type { Wifi } from '../boxWifi'
import './wifi-fields.css'

export default function WifiFields({ value, error, disabled, onChange }: { value: Wifi; error?: string; disabled?: boolean; onChange: (wifi: Wifi) => void }) {
  const id = useId(), [visible, setVisible] = useState(false)
  const plain = { autoComplete: 'off', autoCapitalize: 'off', autoCorrect: 'off', spellCheck: false, disabled } as const
  return (
    <div className="wifi-fields">
      <TextField {...plain} label="WiFi 名称（2.4G）" required value={value.ssid} aria-describedby={error ? id + '-error' : undefined} onChange={e => onChange({ ...value, ssid: e.target.value })} />
      <FormRow label="WiFi 密码" required htmlFor={id}>
        <div className="wifi-fields__secret">
          <input {...plain} id={id} type="text" required value={value.password} aria-describedby={error ? id + '-error' : undefined}
            className={visible ? 'ds-control ds-input' : 'ds-control ds-input wifi-fields__masked'} onChange={e => onChange({ ...value, password: e.target.value })} />
          <Button disabled={disabled} aria-label={visible ? '隐藏密码' : '显示密码'} onClick={() => setVisible(v => !v)}>{visible ? '隐藏' : '显示'}</Button>
        </div>
      </FormRow>
      {error && <p className="wifi-fields__error" id={id + '-error'} role="alert">{error}</p>}
    </div>
  )
}
