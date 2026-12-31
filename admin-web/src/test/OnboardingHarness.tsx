// 只给测试用：把 useGatewayOnboarding 的状态和动作摆成最少的文字和按钮，界面本身由 AddBox 的测试管。
import { useState } from 'react'
import { useAdminPond } from '../AdminPondContext'
import WifiFields from '../deviceBoard/WifiFields'
import { useGatewayOnboarding, type GatewayOnboardingProps } from '../GatewayOnboardingWorkspace'

function Flow(props: GatewayOnboardingProps) {
  const flow = useGatewayOnboarding(props), [name, setName] = useState('新盒子')
  return <>
    <p>{`状态：${flow.session?.phase ?? '未登记'}|${flow.busy ? '忙' : '闲'}|${flow.probe ? '已连接' : '未连接'}`}</p>
    <p>{`记录：${flow.loading ? '读取中' : flow.sessions.map(item => item.phase).join('、') || '没有'}`}</p>
    <p>{`上次登记：${flow.recovery.pending?.body.name ?? '无'}`}</p>
    <p>{`型号：${flow.model?.display_name ?? '无'}`}</p>
    {flow.portMissing && <p>没选到串口</p>}
    {flow.error && <p role="alert">{flow.error}</p>}
    {(flow.readError || flow.recovery.error) && <p role="alert">{flow.readError || flow.recovery.error}</p>}
    <label>名称<input value={name} onChange={event => setName(event.target.value)} /></label>
    <button onClick={() => flow.changeLink('LTE')}>用 4G</button>
    {flow.link === 'LTE' && flow.wifiError && <p role="alert">{flow.wifiError}</p>}
    {flow.model?.network_mode === 'WIFI' && flow.link === 'WIFI' && <WifiFields value={flow.wifi} error={flow.wifiError} disabled={flow.busy} onChange={flow.changeWifi} />}
    <button onClick={() => flow.selectSession(flow.sessions[0])}>选择</button>
    <button disabled={!flow.canDetect} onClick={() => flow.detect()}>连接</button>
    <button onClick={() => flow.start(name)}>安装</button>
    <button onClick={flow.cancel}>取消</button>
  </>
}
/** 换人或换塘就重来，和“加盒子”里一样。 */
export default function OnboardingHarness(props: GatewayOnboardingProps) {
  return <Flow key={(props.accountId ?? '') + ':' + useAdminPond()?.scopeKey} {...props} />
}
