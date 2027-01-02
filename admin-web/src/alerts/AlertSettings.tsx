// 提醒设置：左边塘口/地块列表（开了几项、几人接收、探头问题），右边该单元提醒项 + 接收人 + 发送测试提醒；顶部“公司默认值”。
// AlertPondSettings 也被塘详情抽屉的“提醒”页签单独使用（单塘模式）。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Card, Dialog, EmptyState, ErrorState, ListBar, Loading, PageHeader, Pagination, Pill, Select, compareValues, cx, useListView, type ListView } from '../design'
import type { Member } from '../peopleBoard/api'
import { peopleApi } from '../peopleBoard/people.api'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import { confirmLeave, useUnsavedGuard } from '../companySelection'
import AlertDefaultsDialog from './AlertDefaultsDialog'
import LevelEditor, { rowsChanged, rowsFrom, rowsToSubmit, validateRows, type LevelRow } from './LevelEditor'
import {
  alertError, alertsApi, channelLabels, errorCode, isDenied, myOaState, oaStateText, recipientOaState, type MyChannels, type Recipient, type SettingsUnit, type TestSendResult, type TestStatus, type UnitAlertSettings,
} from './api'
import '../board.css'
import './alerts.css'

const sourceText = { RESPONSIBLE: '塘/地块负责人', MANUAL: '手动添加', MANAGER: '公司负责人' } as const
const fieldSourceText = { ...sourceText, RESPONSIBLE: '地块负责人' } as const
/** 地块可选的土壤四项（土壤温度、湿度、电导率、pH）。 */
const SOIL_CODES = new Set([41301, 41302, 41303, 41304])
/** 这份设置是不是地块的：有按国家标准判断的项，或者可选指标全是土壤四项。 */
export function isFieldSettings(settings: Pick<UnitAlertSettings, 'items' | 'metric_options'>): boolean {
  return settings.items.some(item => item.source === 'STANDARD')
    || (settings.metric_options.length > 0 && settings.metric_options.every(option => SOIL_CODES.has(option.code)))
}
const sourceTone = { RESPONSIBLE: 'info', MANUAL: 'neutral', MANAGER: 'warn' } as const

function channelSummary(r: Recipient, mine: MyChannels | null) {
  const c = r.channels
  return [
    `小程序还能收 ${c.miniapp_remaining} 条`,
    oaStateText[recipientOaState(r, mine)],
    c.sms ? '短信可用' : '没有验证手机号',
  ].join(' · ')
}
// 服务号未开通时，已绑定也发不出去，不算可达
const unreachable = (r: Recipient, mine: MyChannels | null) => r.channels.miniapp_remaining <= 0 && recipientOaState(r, mine) !== 'bound' && !r.channels.sms

/** 读“我的通知方式”（含服务号绑定状态）；读不到只是少了提示，不影响其他功能。 */
function useMyChannels(client: FarmClient, org: string, enabled = true) {
  const [mine, setMine] = useState<MyChannels | null>(null)
  const reload = useCallback(() => { alertsApi.myChannels(client, org).then(setMine).catch(() => undefined) }, [client, org])
  useEffect(() => {
    if (!enabled) return
    let alive = true
    alertsApi.myChannels(client, org).then(value => { if (alive) setMine(value) }).catch(() => { /* 只是提示信息 */ })
    return () => { alive = false }
  }, [client, org, enabled])
  return { mine, reload }
}

// ---------------------------------------------------------------- 接收人

function RecipientsCard({ client, org, settings, canConfigure, onSaved, onReload, mine }: {
  client: FarmClient; org: string; settings: UnitAlertSettings; canConfigure: boolean; onSaved: (next: UnitAlertSettings) => void
  /** 我的通知方式：用来判断服务号是否已开通。 */
  mine: MyChannels | null
  /** 版本冲突后重新读取接收人名单与 recipients_version（不动提醒项草稿）。 */
  onReload: () => Promise<void>
}) {
  const [members, setMembers] = useState<Member[] | null>(null)
  const [membersError, setMembersError] = useState('')
  const [adding, setAdding] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // 解除服务号绑定：先确认，再调用；完成后重读接收人
  const [unbinding, setUnbinding] = useState<Recipient | null>(null)
  const [unbindError, setUnbindError] = useState('')
  const field = isFieldSettings(settings)
  const here = field ? '这块地' : '这口塘'
  const sources = field ? fieldSourceText : sourceText
  const [notice, setNotice] = useState('')

  async function unbind() {
    if (!unbinding) return
    setBusy(true); setUnbindError('')
    try {
      const result = await alertsApi.unbindOa(client, org, unbinding.user_id)
      setNotice(result.removed || result.replayed ? `已解除 ${unbinding.name || '这位成员'} 的服务号绑定。` : `${unbinding.name || '这位成员'} 已经没有服务号绑定。`)
      setUnbinding(null)
      try { await onReload() } catch { /* 名单读不到时下次进入再刷新 */ }
    } catch (reason) {
      setUnbindError(alertError(reason, '没有解除成功，请稍后再试。'))
    } finally { setBusy(false) }
  }

  useEffect(() => {
    if (!canConfigure) return
    let alive = true
    peopleApi.members(client, org)
      .then(list => { if (alive) setMembers(list.filter(m => m.status === 'ACTIVE')) })
      .catch(() => { if (alive) setMembersError('成员名单没有读取成功，暂时不能添加接收人。') })
    return () => { alive = false }
  }, [client, org, canConfigure])

  const manual = settings.recipients.filter(r => r.source === 'MANUAL').map(r => r.user_id)
  // 兜底的公司负责人（MANAGER）不在手动名单里，仍可被手动添加：想保留他再加别人，可以一步把他也加进来。
  // 公司最高负责人可能不是成员名单里的人（例如后台账号授权的负责人），这时按接收人里的名字补进候选。
  const listed = new Set(settings.recipients.filter(r => r.source !== 'MANAGER').map(r => r.user_id))
  const memberCandidates = (members ?? []).filter(m => !listed.has(m.user_id))
  const candidates = [
    ...memberCandidates.map(m => ({ value: m.user_id, label: m.display_name || m.applicant_name || '未命名成员' })),
    ...settings.recipients
      .filter(r => r.source === 'MANAGER' && !memberCandidates.some(m => m.user_id === r.user_id))
      .map(r => ({ value: r.user_id, label: `${r.name || '未命名成员'}（公司负责人）` })),
  ]

  async function save(userIds: string[]) {
    setBusy(true); setError('')
    try {
      const next = await alertsApi.saveRecipients(client, org, settings.unit_id, settings.recipients_version, userIds)
      setAdding('')
      onSaved(next)
    } catch (reason) {
      const message = alertError(reason, '接收人没有保存成功，请稍后再试。')
      if (errorCode(reason) === 'VERSION_CONFLICT') {
        // 别人刚改过名单：读回最新名单和版本，下一次增删用新版本，不会一直冲突
        try { await onReload(); setAdding('') } catch { /* 读不到时提示里已经说明 */ }
        setError(`${message}（已显示最新名单，请重新操作）`)
      } else setError(message)
    } finally { setBusy(false) }
  }

  return (
    <Card title="接收人" headingLevel={3} description={`${sources.RESPONSIBLE}自动接收；可以再手动添加有${here}查看权限的人。`}>
      {settings.recipients_fallback && (
        <p className="alert-callout" data-tone="warn">{here}没有负责人，也没有手动添加的接收人，预警会通知公司负责人。</p>
      )}
      {settings.recipients.length === 0
        ? <p className="alert-muted">没有人会收到{here}的提醒。</p>
        : (
          <ul className="alert-people" aria-label="接收人">
            {settings.recipients.map(r => (
              <li key={r.user_id} className="alert-person">
                <div className="alert-person__main">
                  <span className="alert-person__name">{r.name || '未命名成员'}</span>
                  <Pill tone={sourceTone[r.source]} dot={false}>{sources[r.source]}</Pill>
                </div>
                <p className="alert-person__channels">{channelSummary(r, mine)}</p>
                {unreachable(r, mine) && <p className="alert-error">收不到任何提醒：请让他在小程序里授权提醒、绑定服务号或验证手机号。</p>}
                {canConfigure && (r.source === 'MANUAL' || r.channels.oa_bound) && (
                  <div className="alert-person__actions">
                    {r.channels.oa_bound && <Button size="sm" variant="text" disabled={busy} aria-label={`解除服务号绑定：${r.name || '未命名成员'}`}
                      onClick={() => { setUnbindError(''); setNotice(''); setUnbinding(r) }}>解除服务号绑定</Button>}
                    {r.source === 'MANUAL' && <Button size="sm" disabled={busy} onClick={() => void save(manual.filter(id => id !== r.user_id))}>移除</Button>}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      {canConfigure && (
        <div className="alert-level-add">
          {membersError
            ? <p className="alert-muted">{membersError}</p>
            : (
              <>
                <Select label="添加接收人" value={adding} placeholder={members ? (candidates.length ? '选择成员' : '没有可添加的成员') : '正在读取成员…'}
                  disabled={!members || !candidates.length || busy} onChange={event => setAdding(event.target.value)}
                  options={candidates} />
                <Button loading={busy} disabled={!adding} onClick={() => void save([...manual, adding])}>添加接收人</Button>
              </>
            )}
        </div>
      )}
      {error && <p className="alert-error" role="alert">{error}</p>}
      {notice && <p className="alert-notice" role="status">{notice}</p>}
      <Dialog open={Boolean(unbinding)} role="alertdialog" size="sm" title="解除服务号绑定？" closeOnScrim={false} closeDisabled={busy}
        onClose={() => { if (!busy) setUnbinding(null) }}
        footer={<><Button disabled={busy} onClick={() => setUnbinding(null)}>取消</Button><Button variant="danger" loading={busy} onClick={() => void unbind()}>解除绑定</Button></>}>
        <p className="alert-muted">{`解除后，${unbinding?.name || '这位成员'}在本公司收不到服务号的预警提醒（小程序和短信不受影响）。要恢复，需要他本人在小程序“我的 · 通知方式”里重新绑定。`}</p>
        {unbindError && <p className="alert-error" role="alert">{unbindError}</p>}
      </Dialog>
    </Card>
  )
}

// ---------------------------------------------------------------- 发送测试提醒

const testTone: Record<TestStatus, 'ok' | 'crit' | 'warn' | 'neutral' | 'info'> = { SENT: 'ok', FAILED: 'crit', SKIPPED: 'warn', NOT_CONFIGURED: 'neutral', SENDING: 'info' }
const testText: Record<TestStatus, string> = { SENT: '已送达', FAILED: '失败', SKIPPED: '没有发出', NOT_CONFIGURED: '未配置', SENDING: '结果待确认' }

function myChannelText(c: MyChannels) {
  return [
    !c.miniapp.configured ? '小程序通知未配置' : c.miniapp.remaining == null ? '小程序' : `小程序还能收 ${c.miniapp.remaining} 条`,
    oaStateText[myOaState(c)],
    !c.sms.configured ? '短信未配置' : c.sms.phone_verified ? '短信可用' : '没有验证手机号',
  ].join(' · ')
}

export function TestSendCard({ client, org, channels }: { client: FarmClient; org: string
  /** 由单塘设置传入（与接收人共用一次读取）；单独使用时自己读。 */
  channels?: { mine: MyChannels | null; reload: () => void } }) {
  const own = useMyChannels(client, org, !channels)
  const { mine, reload } = channels ?? own
  const [result, setResult] = useState<TestSendResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function sendTest() {
    setBusy(true); setError('')
    try {
      setResult(await alertsApi.testSend(client, org))
      reload()
    } catch (reason) {
      setError(alertError(reason, '测试提醒没有发出，请稍后再试。'))
    } finally { setBusy(false) }
  }

  return (
    <Card title="发送测试提醒" headingLevel={3} description="只发给你自己：每个可用通道各发一条【测试】消息，看看能不能收到。"
      actions={<Button variant="primary" loading={busy} onClick={() => void sendTest()}>发送测试提醒</Button>}>
      {mine && <p className="alert-muted">你的通知方式：{myChannelText(mine)}</p>}
      {error && <p className="alert-error" role="alert">{error}</p>}
      {result && (
        <ul className="alert-test-results" aria-label="测试结果" aria-live="polite">
          {result.results.map(item => (
            <li key={item.channel}>
              <span className="alert-test-results__channel">{channelLabels[item.channel] ?? item.channel}</span>
              <Pill tone={testTone[item.status] ?? 'neutral'}>{testText[item.status] ?? item.status}</Pill>
              {item.reason && <span className="alert-test-results__reason">{item.reason}</span>}
            </li>
          ))}
        </ul>
      )}
      {result?.replayed && <p className="alert-muted">这是刚才那次发送的结果（没有重复发送）。</p>}
    </Card>
  )
}

// ---------------------------------------------------------------- 单塘设置

export function AlertPondSettings({ client, org, unitId, canConfigure, onSaved, onDirty }: {
  client: FarmClient; org: string; unitId: string; canConfigure: boolean; onSaved?: () => void
  /** 提醒项改了还没保存：左侧列表据此标出来。 */
  onDirty?: (dirty: boolean) => void
}) {
  // 我的通知方式（含服务号是否开通）：接收人列表和测试提醒共用一次读取
  const channels = useMyChannels(client, org)
  const [settings, setSettings] = useState<UnitAlertSettings | null>(null)
  const [rows, setRows] = useState<LevelRow[]>([])
  const [loadError, setLoadError] = useState('')
  const [errors, setErrors] = useState<Record<number, string>>({})
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState('')
  // 版本冲突：保留用户的草稿，记下服务端最新设置，由用户选择“载入最新”或继续用自己的修改
  const [conflict, setConflict] = useState<{ message: string; latest: UnitAlertSettings } | null>(null)
  // 冲突后选了“保留我的修改”：下一次保存会覆盖别人刚保存的设置，保存按钮旁一直提示，直到保存成功或换塘
  const [overwrite, setOverwrite] = useState(false)
  const [saving, setSaving] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const dirty = Boolean(settings && rowsChanged(rows, settings.items))
  useUnsavedGuard(saving || dirty)
  useEffect(() => { onDirty?.(dirty); return () => onDirty?.(false) }, [dirty, onDirty])

  const apply = useCallback((next: UnitAlertSettings) => {
    setSettings(next)
    setRows(rowsFrom(next.items))
    setErrors({})
  }, [])

  useEffect(() => {
    let alive = true
    setSettings(null); setLoadError(''); setNotice(''); setSaveError(''); setConflict(null); setOverwrite(false)
    alertsApi.unitSettings(client, org, unitId)
      .then(value => { if (alive) apply(value) })
      .catch(reason => { if (alive) setLoadError(alertError(reason, '提醒设置没有读取成功。')) })
    return () => { alive = false }
  }, [client, org, unitId, attempt, apply])

  /** 只重读接收人与名单版本，不碰提醒项草稿和提醒项版本。 */
  const reloadRecipients = useCallback(async () => {
    const latest = await alertsApi.unitSettings(client, org, unitId)
    setSettings(current => (current ? { ...current, recipients: latest.recipients, recipients_fallback: latest.recipients_fallback, recipients_version: latest.recipients_version } : latest))
  }, [client, org, unitId])

  async function saveItems() {
    if (!settings) return
    setNotice(''); setSaveError('')
    if (!rows.length) { setErrors({}); setSaveError('请至少保留一项提醒；不想收提醒时把开关关上即可。'); return }
    // 只提交这口塘已经设置过的项，以及用户新开启/改过/新添加的项；没动过的“公司默认值预填项”不提交，
    // 否则第一次保存就会把每个指标都固定成当时的默认值（后端只保存提交的项，未提交的仍按默认值预填显示）。
    const submitted = rowsToSubmit(rows)
    if (!submitted.length) {
      setErrors({})
      // 把已保存的项全部移除、只剩没动过的预填项：不能整塘清空（至少保留一项），提示改用开关
      const removedSaved = settings.items.some(item => item.configured !== false)
      setSaveError(removedSaved
        ? '已保存的提醒项不能全部移除；不想收提醒时，把对应项的开关关上再保存。'
        : '还没有开启或修改任何提醒项，不需要保存。')
      return
    }
    const found = validateRows(submitted)
    setErrors(found)
    if (Object.keys(found).length) { setSaveError('有提醒线没有填对，请按红字修改后再保存。'); return }
    setSaving(true)
    try {
      apply(await alertsApi.saveItems(client, org, unitId, settings.version, submitted.map(row => row.draft)))
      setConflict(null); setOverwrite(false)
      setNotice('提醒项已保存，下一轮检查（约 30 秒内）按新设置判断。')
      onSaved?.()
    } catch (reason) {
      const message = alertError(reason, '提醒项没有保存成功，请稍后再试。')
      if (errorCode(reason) !== 'VERSION_CONFLICT') { setSaveError(message); return }
      try {
        const latest = await alertsApi.unitSettings(client, org, unitId)
        // 草稿不动；版本换成最新，用户确认后再保存就会覆盖别人的修改
        setSettings(current => (current ? { ...latest } : latest))
        setConflict({ message, latest })
      } catch {
        setSaveError(`${message}。最新设置没有读取成功，请稍后再试。`)
      }
    } finally { setSaving(false) }
  }

  if (loadError) return <ErrorState title="没有读取成功" message={loadError} onRetry={() => setAttempt(n => n + 1)} compact />
  if (!settings) return <Loading label="正在读取提醒设置…" compact />
  const field = isFieldSettings(settings)
  return (
    <div className="alert-pond-settings">
      <Card title="提醒项" headingLevel={3}
        description={canConfigure
          ? field
            ? '土壤湿度、pH 没有自设时按国家标准判断；自设了就按你设的线。数值越过预警线并持续设定的分钟数才提醒；越过严重线升级为严重（会发短信）。'
            : '数值越过预警线并持续设定的分钟数才提醒；越过严重线升级为严重（会发短信）。'
          : `你可以查看${field ? '本地块' : '本塘'}的提醒设置；修改需要“提醒设置”权限。`}>
        {conflict && (
          <div className="alert-callout" data-tone="warn" role="alert">
            <strong>{conflict.message}</strong>
            <p>你刚才的修改还在页面上，没有保存。</p>
            <ul className="alert-callout__list">
              <li>“载入最新”：换成别人刚保存的设置，你的修改会丢掉。</li>
              <li>“保留我的修改”：再点“保存提醒项”时，会用你页面上的提醒项<strong>整体覆盖</strong>别人的修改——别人刚开启或改过、而你页面上没有改动的项，会恢复成你页面上的样子或被撤掉。</li>
            </ul>
            <div className="alert-callout__actions">
              <Button size="sm" variant="primary" onClick={() => { setRows(rowsFrom(conflict.latest.items)); setErrors({}); setConflict(null); setOverwrite(false) }}>载入最新</Button>
              <Button size="sm" onClick={() => { setConflict(null); setOverwrite(true) }}>保留我的修改</Button>
            </div>
          </div>
        )}
        <LevelEditor mode="unit" rows={rows} errors={errors} metricOptions={settings.metric_options} readOnly={!canConfigure}
          onChange={next => { setRows(next); setNotice('') }} />
        {canConfigure && (
          <div className="alert-save">
            {saveError && <p className="alert-error" role="alert">{saveError}</p>}
            {notice && <p className="alert-notice" role="status">{notice}</p>}
            {overwrite && !conflict && <p className="alert-muted" id={`alert-overwrite-${unitId}`}>你选择了保留自己的修改：保存会覆盖别人刚保存的提醒设置。</p>}
            <Button variant="primary" loading={saving} onClick={() => void saveItems()}
              aria-describedby={overwrite && !conflict ? `alert-overwrite-${unitId}` : undefined}>保存提醒项</Button>
          </div>
        )}
      </Card>
      <RecipientsCard client={client} org={org} settings={settings} canConfigure={canConfigure} onReload={reloadRecipients} mine={channels.mine}
        onSaved={next => { setSettings(current => (current ? { ...current, recipients: next.recipients, recipients_fallback: next.recipients_fallback, recipients_version: next.recipients_version } : next)); onSaved?.() }} />
      <TestSendCard client={client} org={org} channels={channels} />
    </div>
  )
}

// ---------------------------------------------------------------- 页面

/** 左侧选塘：一行说清开了几项、几个人收；别的问题只写有几个，点开后在右边逐条列。筛选、翻页都不会换掉右边正在改的那一口。 */
function PondList({ list, selected, dirty, onSelect }: { list: ListView<SettingsUnit>; selected: string; dirty: boolean; onSelect: (id: string) => void }) {
  const box = useRef<HTMLUListElement>(null)
  useEffect(() => { if (box.current) box.current.scrollTop = 0 }, [list.page])
  return (
    <div className="alert-settings__side">
    <ListBar list={list} label="塘口和地块" search="塘口、地块名" unit="个" />
    {!list.matched.length && <EmptyState compact title="没有符合条件的塘口或地块" />}
    <ul className="alert-pond-list" aria-label="塘口和地块列表" ref={box}>
      {list.rows.map(unit => {
        // 没开、没人收已经写在行里，不再算一遍
        const others = unit.problems.length - (unit.enabled_count ? 0 : 1) - (unit.recipient_count ? 0 : 1)
        return (
          <li key={unit.unit_id}>
            <button type="button" className={cx('alert-pond-list__item', unit.unit_id === selected && 'is-active')} aria-current={unit.unit_id === selected ? 'true' : undefined}
              onClick={() => onSelect(unit.unit_id)}>
              <span className="alert-pond-list__name">{unit.name}</span>
              {dirty && unit.unit_id === selected ? <Pill tone="warn">还没保存</Pill>
                : <span className={unit.enabled_count ? 'alert-pond-list__meta' : 'alert-pond-list__problem'}>{unit.enabled_count ? `已开 ${unit.enabled_count} 项` : '没开提醒'}</span>}
              <span className="alert-pond-list__meta">{unit.station_name && `${unit.station_name} · `}{unit.recipient_count ? `${unit.recipient_count} 人接收` : <b>没人接收</b>}</span>
              {others > 0 && <span className="alert-pond-list__problem">{others} 个问题</span>}
            </button>
          </li>
        )
      })}
    </ul>
    <Pagination className="ds-pager--narrow" label="塘口和地块" unit="个" page={list.page} pageSize={list.size} total={list.total} onPage={list.setPage} />
    </div>
  )
}

export default function AlertSettings({ local = false }: { local?: boolean }) {
  const { client, org, error, permissions, reload } = useFarmCompany(local)
  // 塘列表连同它所属的公司一起保存：切换公司的那一次渲染里不会用旧公司的塘去读新公司（M15）
  const [loaded, setLoaded] = useState<{ org: string; units: SettingsUnit[] } | null>(null)
  const [listError, setListError] = useState('')
  const [selected, setSelected] = useState('')
  const [defaultsOpen, setDefaultsOpen] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [dirty, setDirty] = useState(false)
  const canRead = permissions.has('iot.alerts.read')
  const canConfigure = permissions.has('iot.alerts.configure')

  useEffect(() => {
    if (!org || !canRead) return
    let alive = true
    setListError('')
    alertsApi.overview(client, org)
      .then(value => {
        if (!alive) return
        // 接口按内部编号排，看着是乱的：同一基地的放一起，再按名称
        const sorted = [...value.units].sort((a, b) => compareValues(a.station_name, b.station_name, 'asc') || compareValues(a.name, b.name, 'asc'))
        setLoaded({ org, units: sorted })
        setSelected(current => (sorted.some(u => u.unit_id === current) ? current : sorted[0]?.unit_id ?? ''))
      })
      .catch(reason => {
        if (!alive) return
        if (isDenied(reason)) setLoaded(null) // 没有权限了，旧名单不留
        setListError(alertError(reason, '塘口和地块列表没有读取成功。'))
      })
    return () => { alive = false }
  }, [client, org, canRead, refresh])
  const units = loaded && loaded.org === org ? loaded.units : null
  const current = units?.find(u => u.unit_id === selected)
  const stationCount = useMemo(() => new Set(units?.map(u => u.station_name)).size, [units])
  const list = useListView(units, {
    id: 'alerts.settings', scope: org, size: 20, sizes: [20],
    text: unit => [unit.name, unit.code],
    filters: {
      ...(stationCount > 1 ? { station: { all: '全部基地', of: (unit: SettingsUnit) => unit.station_name } } : {}),
      state: {
        all: '全部情况', of: (unit: SettingsUnit) => [unit.problems.length ? 'problem' : '', unit.enabled_count ? '' : 'off'],
        options: [{ value: 'problem', label: '有问题' }, { value: 'off', label: '没开提醒' }],
      },
    },
  })
  // 右边改了没保存：换一口之前先问，选“取消”就留在原来那口
  const choose = (id: string) => { if (id !== selected && confirmLeave('切换')) setSelected(id) }
  return (
    <section className="board alerts-page">
      <PageHeader title="提醒设置" description="每口塘、每块地设置哪些指标要提醒、提醒线多少、提醒谁；新塘开启提醒时按公司默认值预填，地块没自设时按国家标准判断。"
        actions={org && canConfigure ? <Button onClick={() => setDefaultsOpen(true)}>公司默认值</Button> : undefined} />
      {error && <ErrorState title="没有读取成功" message={error} onRetry={reload} compact />}
      {!org && !error && <Loading label="正在读取公司…" />}
      {org && !canRead && <EmptyState title="没有查看预警的权限" description="请联系公司负责人开通“预警”权限。" />}
      {org && canRead && (
        !units && listError ? <ErrorState title="没有读取成功" message={listError} onRetry={() => setRefresh(n => n + 1)} />
          : !units ? <Loading label="正在读取塘口和地块…" />
            : !units.length ? <EmptyState title="还没有可以设置的塘口或地块" description="请先在“基地”里建好塘口或地块，或请公司负责人给你分配。" />
              : (
                <div className="alert-settings">
                  <PondList list={list} selected={selected} dirty={dirty} onSelect={choose} />
                  <div className="alert-settings__panel">
                    {/* 保存后重读列表没读到：右边正在改的不动 */}
                    {listError && <ErrorState title="左侧列表没有刷新成功" message={listError} onRetry={() => setRefresh(n => n + 1)} compact />}
                    {/* 窄屏（≤1100）不放长长的列表，改成下拉选择 */}
                    <div className="alert-settings__picker">
                      <Select label="选择塘口/地块" value={selected} onChange={event => choose(event.target.value)}
                        options={units.map(u => ({ value: u.unit_id, label: u.problems.length ? `${u.name}（${u.problems.length} 个问题）` : u.name }))} />
                    </div>
                    {current && (
                      <h2 className="alert-settings__title">{current.name}</h2>
                    )}
                    {current && current.problems.length > 0 && (
                      <ul className="alert-settings__problems" aria-label="当前单元的问题">
                        {current.problems.map(problem => <li key={problem}>{problem}</li>)}
                      </ul>
                    )}
                    {current && (
                      <AlertPondSettings key={`${org}:${selected}`} client={client} org={org} unitId={selected} canConfigure={canConfigure}
                        onSaved={() => setRefresh(n => n + 1)} onDirty={setDirty} />
                    )}
                  </div>
                </div>
              )
      )}
      {defaultsOpen && org && (
        <AlertDefaultsDialog client={client} org={org} onClose={() => setDefaultsOpen(false)} onSaved={() => setRefresh(n => n + 1)} />
      )}
    </section>
  )
}
