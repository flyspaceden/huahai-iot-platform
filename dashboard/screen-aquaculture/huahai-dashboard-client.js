/**
 * Read-only data adapter for 华海AI农业指挥大屏.
 *
 * The browser talks only to REST/WebSocket. Sampling cadence comes from the
 * v2.1 metric registry; this module never generates replacement values.
 */
export class HuahaiDashboardClient {
  constructor({ baseUrl = "", stationId, onSnapshot, onDelta, onError, onConnection, refreshSeconds = 30 }) {
    if (!stationId) throw new Error("stationId is required");
    if (!Number.isInteger(refreshSeconds) || refreshSeconds < 5 || refreshSeconds > 3600) throw new Error('invalid refreshSeconds');
    this.refreshSeconds = refreshSeconds;
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.stationId = stationId;
    this.onSnapshot = onSnapshot ?? (() => {});
    this.onDelta = onDelta ?? (() => {});
    this.onError = onError ?? (() => {});
    this.onConnection = onConnection ?? (() => {});
    this.timers = new Map();
    this.socket = null;
    this.stopped = true;
    this.runId = 0;
    this.channelMode = false;
  }

  async start() {
    const runId = ++this.runId;
    this.stopped = false;
    const channelRead = await this.#probeChannels();
    const [metrics, stations] = await Promise.all([
      this.#json("/api/iot/v1/metrics"),
      this.#json("/api/iot/v1/stations"),
    ]);
    let latest = [];
    let trends = [];
    if (channelRead) {
      this.channelMode = true;
    }
    latest = await this.#json(`/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/latest`);
    const [inspectionsState, adviceState] = await Promise.all([
      this.#safeCollection(`/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/inspections`),
      this.#safeCollection(`/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/decision-advice`),
    ]);
    {
      const trendCodes = [...new Set(latest.map((item) => item.code))];
      const endAt = new Date();
      // REST permits at most 12 codes per query. Fetch every group so later
      // metric pages (including Wuhan's existing readings) retain real trends.
      for (let offset = 0; offset < trendCodes.length; offset += 12) {
        if (this.stopped || runId !== this.runId) return;
        const group = await this.series({
          codes: trendCodes.slice(offset, offset + 12),
          startAt: new Date(endAt.getTime() - 6 * 60 * 60 * 1000),
          endAt,
          maxPointsPerCode: 120,
        }).catch(() => []);
        trends.push(...group);
      }
    }
    if (this.stopped || runId !== this.runId) return;
    this.onSnapshot({
      metrics,
      stations,
      latest,
      trends,
      channelRead,
      inspections: inspectionsState.items,
      inspectionsAvailable: inspectionsState.available,
      advice: adviceState.items,
      adviceAvailable: adviceState.available,
    });
    if (channelRead) this.#scheduleChannels(runId);
    else this.#scheduleMetricGroups(metrics, runId);
    this.#scheduleCatalog(runId);
    this.#connectStream(runId);
  }

  stop() {
    this.stopped = true;
    this.runId += 1;
    for (const timer of this.timers.values()) window.clearTimeout(timer);
    this.timers.clear();
    if (this.socket) this.socket.close();
    this.socket = null;
  }

  async refresh(codes = null) {
    const runId = this.runId;
    if (this.channelMode) {
      const [channelRead, legacyLatest] = await Promise.all([
        this.#json(this.#channelPath()),
        this.#json(`/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/latest`),
      ]);
      if (!this.#isChannelSnapshot(channelRead)) {
        const error = new Error("channel read returned an invalid snapshot");
        error.status = 503;
        throw error;
      }
      if (this.stopped || runId !== this.runId) return channelRead;
      this.onDelta({ event: "channels.snapshot", stationId: this.stationId, channels: channelRead, legacyLatest });
      return channelRead;
    }
    const suffix = codes?.length ? `?codes=${codes.join(",")}` : "";
    const latest = await this.#json(
      `/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/latest${suffix}`,
    );
    if (this.stopped || runId !== this.runId) return latest;
    this.onDelta({ event: "telemetry.snapshot", stationId: this.stationId, latest });
    return latest;
  }

  async refreshStations() {
    const runId = this.runId;
    const stations = await this.#json("/api/iot/v1/stations");
    if (this.stopped || runId !== this.runId) return stations;
    this.onDelta({ event: "stations.snapshot", stationId: this.stationId, stations });
    return stations;
  }

  async series({ codes = null, startAt = null, endAt = null, maxPointsPerCode = 120 } = {}) {
    const params = new URLSearchParams();
    if (codes?.length) params.set("codes", codes.join(","));
    if (startAt) params.set("start_at", startAt.toISOString());
    if (endAt) params.set("end_at", endAt.toISOString());
    if (maxPointsPerCode) params.set("max_points_per_code", String(maxPointsPerCode));
    const suffix = params.size ? `?${params}` : "";
    return this.#json(
      `/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/series${suffix}`,
    );
  }

  #scheduleMetricGroups(metrics, runId) {
    const groups = new Map();
    for (const metric of metrics) {
      if (!metric.storage?.includes("tdengine")) continue;
      // Page polling is independent of the metric's sampling/display metadata.
      const seconds = this.refreshSeconds;
      const group = groups.get(seconds) ?? [];
      group.push(metric.code);
      groups.set(seconds, group);
    }
    for (const [seconds, codes] of groups) {
      for (let index = 0; index < codes.length; index += 12) {
        this.#schedule(seconds, codes.slice(index, index + 12), runId);
      }
    }
  }

  #scheduleChannels(runId) {
    if (this.stopped || runId !== this.runId) return;
    const timer = window.setTimeout(async () => {
      try {
        await this.refresh();
      } catch (error) {
        if (!this.stopped && runId === this.runId) this.onError(error, { channel: "rest" });
      } finally {
        this.#scheduleChannels(runId);
      }
    }, this.refreshSeconds * 1000);
    this.timers.set("channels", timer);
  }

  #schedule(seconds, codes, runId) {
    if (this.stopped || runId !== this.runId) return;
    const timer = window.setTimeout(async () => {
      try {
        await this.refresh(codes);
      } catch (error) {
        if (!this.stopped && runId === this.runId) this.onError(error, { channel: "rest" });
      } finally {
        this.#schedule(seconds, codes, runId);
      }
    }, seconds * 1000);
    this.timers.set(`${seconds}:${codes.join(",")}`, timer);
  }

  #scheduleCatalog(runId) {
    if (this.stopped || runId !== this.runId) return;
    const timer = window.setTimeout(async () => {
      try { await this.refreshStations(); }
      catch (error) {
        if (!this.stopped && runId === this.runId) this.onError(error, { channel: 'catalog' });
      } finally { this.#scheduleCatalog(runId); }
    }, 60_000);
    this.timers.set('station-catalog', timer);
  }

  #connectStream(runId) {
    if (this.stopped || runId !== this.runId) return;
    const url = new URL(`${this.baseUrl || window.location.origin}/api/iot/v1/dashboard/stream`);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    this.socket = new WebSocket(url);
    this.socket.onopen = () => {
      if (this.stopped || runId !== this.runId) return;
      this.onConnection({ state: "open" });
      Promise.all([this.refresh(), this.refreshStations()]).catch((error) => {
        if (!this.stopped && runId === this.runId) this.onError(error, { channel: "rest" });
      });
    };
    this.socket.onmessage = async ({ data }) => {
      try {
        const event = JSON.parse(data);
        if (event.event === "stream.heartbeat") return;
        if (event.event === "stream.gap") {
          try {
            await this.refresh();
          } catch (error) {
            this.onError(error, { channel: "rest" });
          }
          return;
        }
        if (
          this.channelMode
          && ["telemetry.persisted", "observation.persisted", "telemetry.snapshot"].includes(event.event)
        ) {
          try {
            await this.refresh();
          } catch (error) {
            this.onError(error, { channel: "rest" });
          }
          return;
        }
        if (event.node_id && event.node_id !== this.stationId) return;
        if (event.station_id && event.station_id !== this.stationId) return;
        if (event.event === "telemetry.persisted") {
          this.onDelta(event);
          return;
        }
        if (event.event === "observation.persisted") {
          this.onDelta(event);
          if (event.code === 40105) await this.refreshStations();
          return;
        }
        if (event.event === "advice.approved") {
          const adviceState = await this.#safeCollection(
            `/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/decision-advice`,
          );
          this.onDelta({ event: "advice.snapshot", stationId: this.stationId, advice: adviceState.items, adviceAvailable: adviceState.available });
          return;
        }
        // A database enqueue is durable but may not yet be visible in TDengine;
        // scheduled REST snapshots remain authoritative for that path.
        if (event.event !== "telemetry.enqueued") this.onDelta(event);
      } catch (error) {
        if (!this.stopped && runId === this.runId) this.onError(error, { channel: "websocket" });
      }
    };
    this.socket.onerror = (error) => {
      if (!this.stopped && runId === this.runId) this.onError(error, { channel: "websocket" });
    };
    this.socket.onclose = () => {
      if (!this.stopped && runId === this.runId) {
        this.onConnection({ state: "reconnecting" });
        window.setTimeout(() => this.#connectStream(runId), 3000);
      }
    };
  }

  async #safeCollection(path) {
    try {
      return { items: await this.#json(path), available: true };
    } catch (error) {
      if (error?.status === 503 || error?.status === 404) {
        return { items: [], available: false };
      }
      throw error;
    }
  }

  #channelPath() {
    return `/api/iot/v1/stations/${encodeURIComponent(this.stationId)}/channels`;
  }

  #isChannelSnapshot(value) {
    return value && typeof value === "object"
      && value.station_id === this.stationId
      && Array.isArray(value.latest)
      && Array.isArray(value.trends)
      && Array.isArray(value.active_v2_nodes);
  }

  async #probeChannels() {
    try {
      const value = await this.#json(this.#channelPath());
      if (this.#isChannelSnapshot(value)) {
        // An installed v2 API does not imply that every station migrated.
        return value.latest.length || value.active_v2_nodes.length ? value : null;
      }
      // A legacy API may route the unknown path to a JSON empty collection.
      // Preserve the established screen in that explicit no-v2 shape.
      if (Array.isArray(value)) return null;
      const error = new Error("channel read returned an invalid snapshot");
      error.status = 503;
      throw error;
    } catch (error) {
      // A 404 is the compatibility signal for a feature-disabled/older API.
      // Other failures must surface as unavailable rather than silently
      // replacing stored v2 rows with legacy or demo values.
      if (
        error?.status === 404
        && (!error.reason || error.reason === "Not Found" || error.reason === "CHANNEL_READ_DISABLED")
      ) return null;
      throw error;
    }
  }

  async #json(path) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 8000);
    let response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
        cache: "no-store",
        signal: controller.signal,
      });
    } finally {
      window.clearTimeout(timeout);
    }
    if (!response.ok) {
      const error = new Error(`request failed with HTTP ${response.status}`);
      error.status = response.status;
      try {
        const body = await response.json();
        error.reason = body?.reason_code || body?.detail || null;
      } catch (_) {
        error.reason = null;
      }
      throw error;
    }
    return response.json();
  }
}
