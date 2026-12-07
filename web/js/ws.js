export class TrackSocket {
  constructor(onMessage, onStatus) {
    this.onMessage = onMessage;
    this.onStatus = onStatus;
    this.cluster = "all";
    this.ws = null;
    this.retry = 0;
    this.closedByUs = false;
    this.timer = null;
  }

  connect(cluster) {
    this.cluster = cluster || this.cluster;
    this.closedByUs = false;
    if (this.ws) {
      this.closedByUs = true;
      this.ws.close();
      this.ws = null;
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${window.location.host}/ws/tracks?cluster=${encodeURIComponent(this.cluster)}`;
    this.onStatus?.("connecting");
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
        this.onMessage(JSON.parse(event.data));
      } catch (err) {
        console.warn("bad ws payload", err);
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
    const delay = Math.min(12000, 800 * 2 ** this.retry++);
    this.timer = setTimeout(() => this.connect(this.cluster), delay);
  }

  close() {
    this.closedByUs = true;
    clearTimeout(this.timer);
    this.ws?.close();
  }
}
