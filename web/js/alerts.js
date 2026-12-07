export class AlertFeed {
  constructor({ onSnapshot, onStatus } = {}) {
    this.onSnapshot = onSnapshot;
    this.onStatus = onStatus;
    this.ws = null;
    this.retry = 0;
    this.closedByUs = false;
    this.timer = null;
    this.seen = new Set();
  }

  connect() {
    this.closedByUs = false;
    this.onStatus?.("connecting");
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${window.location.host}/ws/alerts`;
    try {
      this.ws = new WebSocket(url);
    } catch (err) {
      this.scheduleReconnect();
      return;
    }
    this.ws.onopen = () => {
      this.retry = 0;
      this.onStatus?.("live");
    };
    this.ws.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);
        const events = payload.events || [];
        const fresh = events.filter((item) => !this.seen.has(item.id));
        for (const item of events) this.seen.add(item.id);
        if (this.seen.size > 400) this.seen = new Set(events.map((item) => item.id));
        this.onSnapshot?.(payload, fresh);
      } catch (err) {
        console.warn("bad alert payload", err);
      }
    };
    this.ws.onerror = () => this.onStatus?.("degraded");
    this.ws.onclose = () => {
      if (this.closedByUs) return;
      this.onStatus?.("reconnecting");
      this.scheduleReconnect();
    };
  }

  scheduleReconnect() {
    clearTimeout(this.timer);
    const delay = Math.min(15000, 900 * 2 ** this.retry++);
    this.timer = setTimeout(() => this.connect(), delay);
  }

  close() {
    this.closedByUs = true;
    clearTimeout(this.timer);
    this.ws?.close();
  }
}
