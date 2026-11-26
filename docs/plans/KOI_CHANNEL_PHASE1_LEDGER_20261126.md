# 锦鲤通道第 1 步执行台账（裁定与遗留小问题）

执行过程的原始台账，保留全部裁定（Ruling）和遗留的小问题（minor deferred），供后续修复和上线前核对。


Spec: docs/plans/KOI_CHANNEL_DESIGN_20261125.md
Repos: backend = this worktree (branch claude/koi-channel, plan base b754411); miniapp = /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126 (branch claude/mini-koi, base 9c317b4, config.js copied)
User directives (2026-11-26): implementers model=opus effort=medium; task reviewers opus high; final review opus xhigh; non-conflicting tasks may run in parallel on different agents. Default koi alerts ON automatically; no SMS (both already in plan Task 8).
Test DB for this plan: HUAI_TEST_PG_NAME=huahai-koi-pg16 HUAI_TEST_PG_PORT=55831 scripts/dev/live_test_db.sh up  (55801 etc. belong to other sessions)

## Pre-flight scan
| Pair / task | shared file / interface | finding |
|---|---|---|
| 1→5,6,8 | farm.company_business_type(), bootstrap.organization.business_type | consistent |
| 1→9 | bootstrap.organization.business_type ('AQUACULTURE'/'KOI') | consistent; 9 can run parallel with 1 |
| 3→5,6,7,8 | INDICATORS, rate, danger_line, TEXTS, FORBIDDEN_TERMS | consistent |
| 4→6,8 | metric codes 41212/41213 | consistent |
| 5,6,7 | api.py, nginx map, DEPLOYMENT.md, route count test | same files → sequential |
| 6→8 | koi_board.py summary field (8 replaces null) | consistent, sequential |
| 2,3,4 | disjoint files (admin-web / new koi_*.py / metrics+seed) | parallel OK; each commits only own files |
| 10,11,12 | services/koi.js (10 creates; 11,12 consume); app.json subPackages (11 adds both koi/metric and koi/manual) | 10→11→12 sequential |
| 9→10,13 | farm.isKoi/words | consistent |
| 13 vs 10 | disjoint (user/people/alerts/devices/structure vs home/koi-home/services/koi.js/app.wxss) | parallel OK after 9 |
| Task 1 self | test sketch uses admin_client/valid_body/version_fields not defined | Ruling: implementer defines them following tests/admin patterns — sketch is illustrative — cost: none |
| Task 3 self | bands table consistent with test cases (checked boundaries temp/do/ph/orp/salinity/gh/chlorine) | ok |
| Task 6 self | low-temp notice level "OK或WARN" | Ruling: notice level = that tile's level — trivial |
| Task 8 self | consistent with spec 5.3 (warn only, auto-enable once) | ok |
| Task 13 self | "管理员" = existing company super admin role | Ruling: reuse existing role codes, only relabel — cost low |
No plan-mandated defects found.

## Progress
Task 1: dispatched (backend BASE b754411)
Task 9: dispatched (miniapp BASE 9c317b4)
Ruling: Tasks 3 and 4 run in separate worktrees (../huahai-iot-platform-koi-t3 branch claude/koi-t3, ../huahai-iot-platform-koi-t4 branch claude/koi-t4, both from b754411) so per-task diffs stay clean; merged into claude/koi-channel after review — disjoint files, cost: one merge commit each.
Task 3: dispatched (BASE b754411, worktree koi-t3)
Task 4: dispatched (BASE b754411, worktree koi-t4)
Task 9: implementer DONE_WITH_CONCERNS ab59b9e. Ruling: koi pagePaths use leading '/' like existing TABS (brief omitted it) — required for route()/switchTab — cost none. Ruling: baseline already red (npm run check: reports/index.wxml missing reload — known old issue; navigation.test.js vm require; 61 npm test failures identical on 9c317b4) — out of scope, recorded for acceptance (T14) — cost: acceptance must compare against baseline failure list, not zero.
Task 13: dispatched (worktree ../huahai-iot-miniapp-koi-t13 branch claude/mini-koi-t13, BASE ab59b9e; merge into claude/mini-koi after review)
Task 3: implementer DONE 953dc71 (concerns). Ruling: Indicator gets extra field has_danger (default True; False for gh/ec/tds) — needed to tell "no danger level" apart — cost low. Ruling: chlorine danger_line (0,0) accepted (manual indicator, never used for probe alert lines). Note for all later backend dispatches: run tests with `uv run --extra dev pytest …` (plain uv run picks anaconda py3.9).
Task 9: complete (commits 9c317b4..ab59b9e, review clean; 4 Minor noted: brittle source-string test, weak aquaculture check, route() toast wording for koi on hidden tabs, businessType() ignores readiness — carry #3/#4 to final review)
Ruling: miniapp Tasks 10–12 start before backend 6–8 finish, coding against the response shapes fixed in the plan (Task 6/7 Interfaces); tests use fakes; real integration in T14 — cost: possible small shape fixes later.
Task 10: dispatched (miniapp worktree, BASE ab59b9e)
Task 3: review → Needs fixes: Important NaN rated DANGER (rate) + swing order-dependent with NaN.
Ruling: reviewer Minor 1 (chlorine text: 晾晒/曝气 doesn't remove chloramine) and Minor 2 (gh text implies 补碱 raises GH) are farmer-facing factual errors → folded into fix round 1 — cost: tiny.
Task 3: minor (deferred): catalog field table test (unit/group/kind/code); rate cases for turbidity/cyano; _i type hints; docstring note on None/unknown key.
Task 3: fix round 1/5 (4 addressed, 0 open; commits 953dc71..7c03ceb)
Task 3: complete (commits b754411..7c03ceb on claude/koi-t3, review clean) — merge into claude/koi-channel after Task 1 finishes (don't touch that worktree while T1 runs)
Task 3: minor (deferred): swing() typed list[float]; callers must not pass None.
Task 13: implementer DONE_WITH_CONCERNS 7d23586 (concerns: 设备与报修 no perm gate; role descriptions self-written; editing MANAGER in koi offers only 员工 with nothing preselected; some 塘 text out of scope; identity card shows original role names) → to review
Task 10: implementer DONE_WITH_CONCERNS c22b436.
Ruling (pre-review, correctness): concern 1 — enabling page-level pull-down refresh on pages/home changes aquaculture behavior (violates "水产不变") → revert it; koi page refreshes on onShow (already) — pull-to-refresh for koi dropped in v1 — cost: koi users can't pull to refresh, small.
Ruling: concern 2 — koi company admins must still see the "X 人申请加入" approval banner (people management exists for koi) → move banner outside the wx:if/else so both see it — cost small.
Ruling: concern 5 — SCREEN_VIEWER at a koi company sees the pool page: accepted (big-screen is a non-goal for koi; pool page is read-only).
Ruling: concern 3 — manual page params are unit_id & key; carry into Task 12 dispatch.
Task 13: review Approved. Ruling: reviewer Minor 1 (IAM_COOKIE restore-failure setData doesn't reset new flags → aquaculture display differs) breaks the absolute "水产不变" constraint → fix round 1; Minor 2 (员工 description should list 看水质、处理预警 per spec §6) folded in — cost tiny.
Task 13: minor (deferred): structure page detects koi via words.unit==='鱼池'; identity card on 我的 still shows original role names; out-of-scope 塘 text (people "改职责和塘", pondRegistry, services/devices); 设备与报修 entry not hidden by devices.canView.
Task 10: to review (BASE ab59b9e HEAD f077639)
Task 11: dispatched (worktree ../huahai-iot-miniapp-koi-t11 branch claude/mini-koi-t11, BASE f077639)
Task 13: fix round 1/5 (2 addressed, 0 open; commits 7d23586..601b8fd)
Task 13: complete (commits ab59b9e..601b8fd, review clean) — merged into claude/mini-koi
Task 13: minor (deferred): restore-failure test uses aquaculture fixture so koiEntries reset isn't really exercised.
Task 10: review → Needs fixes: Important (1) failed pool switch shows old pool's data under new name; (2) hard-coded rgba notice colors + crit notice contrast ~4.1:1. Ruling: fold Minor 3 (“· AI” label only when source AI — brief deviation), 4 (low-temp notice tone not warn), 5 (block switching while loading) into round 1 — cost small.
Task 10: minor (deferred): loading text uses .empty instead of .ui-loading; no persistence/stale-response tests; DevTools visual check pending (T14).
Task 4: implementer DONE 353fd39 (notes: metadata CRUD test count 49→51 with limit=200; 62 pre-existing admin/farm failures; run tests via python -m pytest after uv sync --all-extras) → to review
Task 10: fix round 1/5 (5 addressed, 0 open; commits 0429aaa..18b6f92)
Task 10: complete (commits ab59b9e..18b6f92 excluding merge 0429aaa, review clean)
Task 10: minor (deferred): after failed switch the summary card says "今天的摘要还没生成" under the error; 重试 after failed switch reloads remembered pool (p1) and tapping p2 again is a no-op — UX, final review should triage.
Task 1: implementer DONE_WITH_CONCERNS 7235949. Notes: test DB `live_test_db.sh up` stops at 024 (empty history contract in local DB, _history_contract_ok() already false) — implementer applied 025–027 + 040 by hand; only "unchanged by 040" provable locally. payload_hash includes business_type only when non-AQUACULTURE (keeps old hashes). Real open-company fields are super_admin_name/super_admin_phone, Idempotency-Key header, responses wrapped in data.
Task 2: dispatched (worktree ../huahai-iot-platform-koi-t2 branch claude/koi-t2, BASE 7235949)
Task 4: complete (commits b754411..353fd39 on claude/koi-t4, review clean)
Task 4: Ruling (load-bearing, from reviewer ⚠️): once register_koi_metric_catalog.py runs in prod, 41212/41213 become READY and appear in every company's alert metric dropdown (alert_settings.metric_options etc.) — violates "水产不变". Carry into Task 8: alert-setting metric options (unit settings + defaults) exclude 41212/41213 for non-KOI companies, with an aquaculture-unchanged test — cost: small filter.
Task 4: minor (deferred): script test covers only check mode; DEFAULT_HELPER hard-coded abs path (inherited pattern); seed vs script metadata differ (as 41210/41211); old aquaculture dashboard will query 2 extra empty trends; metrics.py header doesn't mention koi.
Task 11: implementer DONE_WITH_CONCERNS 429e10b (placeholder koi/manual page; 去填数 shown without permission check; tokens.js gains warn/ok; axis covers returned data).
Ruling (plan gap): Task 7 detail response gains `can_submit_manual` (same meaning as board's) — carry into Task 7 dispatch; Task 11 shows 去填数 only when `can_submit_manual && manual_allowed` — applied before review — cost small.
Task 1: complete (commits b754411..7235949, review clean)
Task 1: minor (deferred): admin_rpc.function_organization_context lacks business_type (admin-side record shows AQUACULTURE inside module-read contexts); re-running 011 after 040 creates ambiguous overload — doc warning; deploy order: run 040 before code; pre-040 cached replays lack business_type; verify _history_contract_ok() before/after 040 on test server (T14/deploy).
Merged claude/koi-t3 and claude/koi-t4 into claude/koi-channel.
Task 11: review → Needs fixes: Important null/blank readings plotted as 0. Ruling: fold Minor 2 (all-invalid data → show empty text), 3 (stale alert target while switching indicators), 5 (hard-coded #FFF / rgba in metric wxss → variables) into round 1; 7th day-stat cell (比上周同一天) accepted — backend supplies vs_last_week — cost none.
Task 11: minor (deferred): single-timestamp tick label repeated; gaps bridged in line; 1d range may show MM/DD labels if span >24h.
Task 5: dispatched (BASE 520d048 on claude/koi-channel)
Task 2: implementer DONE_WITH_CONCERNS 30ea7f8 (no manual browser check; back-to-水产 copy self-written; 改类型 only on list row) → to review
Task 11: fix round 1/5 (4 addressed, 0 open; commits deaa2f6..85438c0)
Task 11: complete (commits f077639..85438c0, review clean) — merged into claude/mini-koi as 44d0395 (controller resolved additive app.wxss conflict: kept both sides' new variables; koi tests 50/0 after merge)
Task 12: dispatched (miniapp worktree, BASE 44d0395)
Task 2: complete (commits 7235949..30ea7f8 on claude/koi-t2, review clean). Ruling: Step 4 manual browser check moved to T14 acceptance (needs running backend + platform admin login) — cost: UI glitch found later. Merge t2 into koi-channel after Task 5 finishes (T5 running in that worktree).
Task 2: minor (deferred): reverse copy (改回水产养殖) self-written — needs user sign-off; deploy order — backend+040 before admin-web (open sends business_type, model extra=forbid); stale row version window after change; notice state reuses `renamed`; untested RESPONSE_INVALID re-read path.
Task 12: implementer DONE 2760cb4 → to review
Task 12: complete (commits 44d0395..2760cb4, review clean). Ruling: "最近 10 条" = per currently selected indicator — fits the page (indicator chosen first) — cost low.
Task 12: minor (deferred): default measured_at fixed at onLoad (stale after long test/background) — worth a follow-up; comma decimals rejected with generic message; modal title hard-coded 余氯提醒; tz fallback skips zoneForStation; command ids survive company switch; AUTH_REQUIRED writes save-error area; test gaps (concurrent save, out-of-order list, 0.05, comma); name-fallback for own record brittle.
Task 5: implementer DONE_WITH_CONCERNS 6690057 (route-count test pre-broken; accepts command_id and client_command_id; measured_at +5min tolerance; koi_water item visible in all companies' role settings; 041 bumps 4 role versions + redefines ensure_runtime_task_actor) → to review
Task 5: review → Needs fixes: Important (1) void/submit/readings check unit before require_koi → aquaculture gets 404 not 409 KOI_ONLY; (2) plan-mandated conflict: koi_water permission item visible to aquaculture companies.
Ruling on (2): spec anti-goal "现有水产养殖公司的界面和数据有任何变化" wins over plan text. Company-facing views (GET {ORG}/permissions catalog, member permission page, company role/permission views) hide the koi_water item / koi.water.submit for non-KOI companies; platform-wide 职责设置 (platform super admin only) may show it, labelled as 锦鲤专用. Effective-permission sets may still contain the code server-side (invisible). Add aquaculture-unchanged test pinning the company-facing payloads — cost: small filter; if wrong, item shows later via a one-line change.
Fold in Minor 6 (test admin non-recorder void). Minor (deferred): route-level gate 403 before KOI_ONLY for members lacking codes; version bump writes no role_default_events row; +5min future tolerance on measured_at (accepted: clock skew); fixture flips shared dev org type; DB CHECK list duplicates manual_allowed list; route-count test pre-broken (repair separately).
Task 5: fix round 1/5 (2 addressed, 1 open — koi code still leaks via member_directory.summarize: members list/detail, configuration-preview, join-request decision, /me/managed-members; commits 6690057..3232eeb)
Ruling for round 2: fix at the source — the effective-permission computation for a membership (member_permissions / role_items / owner all-codes path) drops koi.water.submit when that membership's company is not KOI; then every consumer is clean. Keep audit previous_grants reading raw overrides (minor from re-review). Cost: small.
Task 5: minor (deferred): KOI company admins' 个人调整 drawer may show koi_water without label (admin /permission-items hides it for non-platform); identity-level /role-definitions shows koi_water to users in both company types.
Task 5: fix round 2/5 (2 addressed, 0 open; commits 3232eeb..2ccab0f)
Task 5: complete (commits 520d048..2ccab0f, review clean)
Task 5: notes for later tasks: route_permission returns None for writes under units/{id}/koi/* — new koi writes must call require_koi then tx.require in-tx; koi.water.submit filtered at member_permissions by company type; SQL farm.role_allows_farm doesn't know company type (unused for koi today); local_fixture adds koi code to legacy baseline.
Merged claude/koi-t2 into claude/koi-channel.
Task 6: dispatched
Task 6: implementer DONE_WITH_CONCERNS 64d4e32. Ruling (pre-review): pool list includes only unit_type='POND' — spec §6 "鱼池 = 现有的塘（POND）" — applied before review. Real-telemetry e2e → T14. Quality≠GOOD→ABNORMAL left for reviewer to judge.
Task 6: complete (commits 75d5ecd..31bb1dc, review clean). Ruling: quality≠GOOD → ABNORMAL accepted (SUSPECT only on calibration FAIL / inactive metric; BAD = out of physical range) — cost: a calibration-failed probe shows 读数异常 instead of value.
Task 6: minor (deferred): no unit test of real probe-row parsing (_probe_readings/_day_series); PROBE_CODES exactly at overview_iot cap 12 (13th would silently blank all probe tiles) — add assert; _guarded swallows all psycopg errors; swing w/o probe says "数据不足 12 小时"; 12h = first-to-last span; swing computed though current reading stale; value_text 3-decimal rounding (nh3); archived pond board reachable by id; mixed tz offsets in observed_at; pool list ~61 queries at 20 pools — time in T14.
Task 7: dispatched (BASE 31bb1dc)
Task 7: implementer DONE ed68f05 (alert_line only from enabled items; bands add DANGER entries from danger_line; nh3 detail up to 9 telemetry queries) → to review
Task 7: complete (commits 31bb1dc..ed68f05, review clean). Ruling: alert_line only from enabled alert items — a disabled line never fires, so drawing it would mislead — cost: one token to flip.
Task 7: minor (deferred): swing series start at now−days not local midnight (partial first/last day plotted); day_stats from 5-min last-observation samples; nh3 bucket-start times drop midnight-straddling bucket; no midnight-boundary test; ~12 queries per nh3 detail; cross-module private access (_unit_rows/_probe_readings/_valid_channel); _bucket docstring names wrong SQL fn; range not in OpenAPI.
Task 8: dispatched (BASE ed68f05)
Task 8: implementer DONE_WITH_CONCERNS 8e7d7f1 (switched companies keep old defaults, only those auto-enabled; LLM call inside serializable tx; Chinese numerals bypass validate_text; 数据不足 summary not regenerated same day; systemd interval from env) → to review
Task 8: review → Needs fixes: Important (1) transient telemetry error / late data persists "数据不足" all day; (2) LLM calls inside one serializable tx for all ponds (minutes, repeated on 40001 retry).
Ruling (1): never persist a row when coverage<12h or any series read failed; skip the pond so a later round retries; board shows summary=null ("今天的摘要还没生成") until a real row exists — deviates from plan's stored "数据不足" text, spec only requires no blank/no error — cost: wording.
Ruling (2): run_once processes at most 3 ponds per call; koi_routine_once loops run_once in separate transactions until 0 generated or a per-round cap (e.g. 20 batches) — keeps run_once signature.
Ruling (concern 1): switched aquaculture→koi companies keep their company defaults (spec "原有规则不动"); surface to user at the end (winter 15°C warn) — no code change now.
Task 8: minor (deferred): validate_text ignores Chinese numerals; FORBIDDEN_TERMS short; coverage = span not filled buckets; severity label may contradict min/max; DEPLOYMENT overstates startup failure; seed failure skips summaries that round; no tests for 12-item cap skip / switched-company values.
Task 8: fix round 1/5 (2 addressed, 0 open; commits 8e7d7f1..8fcbb2a)
Task 8: complete (commits ed68f05..8fcbb2a, review clean)
Task 8: minor (deferred): >60 data-short ponds can starve later ponds (cap counts skipped ponds); empty exclude list never run against real DB; advisory lock taken after first statement under SERIALIZABLE (pre-existing pattern); non-telemetry errors abort whole batch.
Task 14: dispatched (backend HEAD 8fcbb2a, miniapp HEAD 2760cb4)
Task 14: complete (commit a4d5a6e acceptance record): 23 PASS / 2 FAIL / 3 NOT RUN. Defects: D1 High /koi/pools 41–46 s for 20 ponds (> 20 s mini program timeout) — per-pond _day_series telemetry calls ~1.1 s each; D2 Important aquaculture /overview-settings (and pond_alerts, alert_rule_center, alert_rule_imports, quality_reports catalogs) list 41212/41213; D3 Medium detail slow (nh3 8–12 s, do/tan 4–5.5 s); D4 Minor pool names string-sorted; D5 Minor KOI→AQUACULTURE leaves 41212/41213 default rows listed in alert-items; D6 Minor test_koi_business_type_040 fails when any real KOI company exists; O1 ponds with legacy explicit point bindings show 危险 but get no auto-enabled lines/alerts. NOT RUN: miniapp visual, admin-web browser, page-by-page aquaculture comparison (need a person).
Final review: dispatched (backend b754411..a4d5a6e, miniapp 9c317b4..2760cb4)
Final review: With fixes. C1 pools linear (=D1); I1 telemetry read cost scales with whole station (cheap part now, structural fix to evaluate with real-rate data); I2 catalogs leak 41212/41213 to aquaculture (=D2); I3 040 down breaks 042 functions for all companies; I4 DEPLOYMENT gaps (040 section, register script, release order, wrong 041-first note); I5 switched companies auto-enable with aquaculture defaults.
Ruling (supersedes Task 8 concern-1 ruling): koi auto-enable always uses koi constant values (042 KOI branch), company alert_defaults and existing alert_items untouched — reviewer + winter 15°C continuous warnings — cost: a koi company that tuned its defaults won't see them used for auto-enable (they can still edit lines).
Ruling: fix wave scope = C1, D4, I1 cheap part, I2, I3, I4, I5, M1, M8, M11, T8 validate_text hardening, miniapp M1–M7 + identity card. Deferred to user/later: I1 structural fix (needs real-rate perf test), D5, D6, other ledger minors, "改回水产养殖" copy sign-off, probe models, human visual checks F1–F3.
Final fix wave: dispatched (findings file final-fix-findings.md)
Final fix wave: done (backend a4d5a6e..b696086, miniapp 2760cb4..71bd9a1). Timings: pools 1.1 s (was 41–46), board 2.3 s, DO 1d 1.3 s, nh3 1d 3.2–3.8 s. Not fixed: I1 structural (nh3 3/7/30d ~10 s). → scoped re-review
Final fix wave re-review: Clean (4 Minor: T8 regex false positives e.g. 试剂盒/换水一次 and misses 二十五摄氏度; re-running 041 after 043 widens UPDATE; DEPLOYMENT rollback should require deactivating 41212/41213; resample microsecond lower bound nit).
