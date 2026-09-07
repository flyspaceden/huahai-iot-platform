// Read-only public projection. This client never creates fallback observations.
const knownStatuses = new Set(['normal', 'attention', 'candidate', 'active', 'critical', 'recovering', 'recovered', 'stale', 'quality']);
const finiteOrNull = value => value == null || (typeof value === 'number' && Number.isFinite(value));
export function validateSnapshot(value, expectedStation) {
  if (!value || value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY'
      || !Array.isArray(value.units)) throw new Error('预警数据格式不正确');
  if (expectedStation && value.station_code !== expectedStation) throw new Error('预警基地与当前选择不一致');
  for (const unit of value.units) {
    if (!unit || typeof value.station_id !== 'string' || unit.station_id !== value.station_id
        || typeof unit.id !== 'string' || !unit.id || typeof unit.species_name !== 'string'
        || typeof unit.unit_name !== 'string' || typeof unit.growth_stage !== 'string'
        || typeof unit.run_id !== 'string' || !Number.isInteger(unit.version) || unit.version < 1
        || !Number.isInteger(unit.rule_version) || unit.rule_version < 1
        || !unit.rule || typeof unit.rule.metric_key !== 'string' || typeof unit.rule.metric_name !== 'string'
        || typeof unit.rule.unit !== 'string' || typeof unit.rule.basis_note !== 'string'
        || !finiteOrNull(unit.rule.min) || !finiteOrNull(unit.rule.max)
        || !Number.isFinite(unit.rule.duration_seconds) || !Number.isFinite(unit.rule.recovery_seconds)
        || !unit.evaluation || !knownStatuses.has(unit.evaluation.status)
        || !finiteOrNull(unit.evaluation.last_value)
        || !Array.isArray(unit.metrics) || !Array.isArray(unit.readings)
        || !Array.isArray(unit.evaluation.transitions)) throw new Error('预警记录不完整');
    if (unit.metrics.some(metric => !metric || typeof metric.key !== 'string' || typeof metric.name !== 'string'
        || typeof metric.unit !== 'string' || !finiteOrNull(metric.value) || !finiteOrNull(metric.min) || !finiteOrNull(metric.max))
        || unit.readings.some(row => !row || !Number.isFinite(row.offset_seconds) || row.offset_seconds < 0
          || !finiteOrNull(row.value) || typeof row.unit !== 'string' || typeof row.quality !== 'string')
        || unit.evaluation.transitions.some(event => !event || typeof event.type !== 'string'
          || !Number.isFinite(event.at_seconds) || event.at_seconds < 0)
        || (unit.ack != null && (typeof unit.ack.at !== 'string' || !Number.isFinite(Date.parse(unit.ack.at))))) {
      throw new Error('预警证据格式不正确');
    }
  }
  return value;
}

export class AquacultureSharedClient {
  constructor({ onData, onError, fetcher = (...args) => fetch(...args), interval = 15000 }) {
    this.onData = onData; this.onError = onError; this.fetcher = fetcher; this.interval = interval;
    this.generation = 0; this.timer = null; this.controller = null;
  }
  stop() {
    this.generation++; clearTimeout(this.timer); this.timer = null;
    this.controller?.abort(); this.controller = null;
  }
  start(station, { poll = false } = {}) {
    this.stop();
    const generation = this.generation;
    const load = async () => {
      if (generation !== this.generation) return;
      this.controller = new AbortController();
      try {
        const response = await this.fetcher(`/api/iot/v1/stations/${encodeURIComponent(station)}/aquaculture`, {
          signal: this.controller.signal, cache: 'no-store', headers: { Accept: 'application/json' },
        });
        if (!response.ok) throw new Error('数据库预警服务暂不可用');
        const snapshot = validateSnapshot(await response.json(), station);
        if (generation === this.generation) this.onData(snapshot);
      } catch (error) {
        if (generation === this.generation && error.name !== 'AbortError') this.onError(error);
      } finally {
        if (poll && generation === this.generation) this.timer = setTimeout(load, this.interval);
      }
    };
    return load();
  }
}
