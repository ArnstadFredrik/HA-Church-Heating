/* Entry point for HA custom panel (church-heating-admin-panel).
 *
 * ha-panel-custom laster denne modulen og oppretter elementet som er nevnt
 * i panel-konfigen ("church-heating-admin-panel"). Elementet embedder selve
 * UI-en (www/index.html) i en iframe.
 *
 * Iframen kan ikke autentisere seg med cookies (Home Assistant bruker
 * bearer-tokens), så panelet videresender gjeldende access-token via
 * postMessage hver gang det endrer seg.
 */

const TARGET_ORIGIN = window.location.origin;

class ChurchHeatingAdminPanel extends HTMLElement {
  connectedCallback() {
    if (this._iframe) {
      return;
    }
    const iframe = document.createElement("iframe");
    iframe.style.cssText = [
      "border: 0",
      "width: 100%",
      "height: 100%",
      "min-height: calc(100vh - var(--header-height, 56px))",
      "display: block",
      "background-color: var(--primary-background-color, #fafafa)",
    ].join("; ");
    // Cache-busting: ny URL ved hver panelåpning, så HACS-oppdateringer
    // til www/index.html aldri sitter fast i browser-cachen
    iframe.src = `/church_heating/www/index.html?v=${Date.now()}`;
    iframe.addEventListener("load", () => this._postToken());
    this.appendChild(iframe);
    this._iframe = iframe;
    this._lastToken = undefined;
  }

  _currentToken() {
    const auth = this._hass && this._hass.auth;
    if (!auth) {
      return undefined;
    }
    return auth.accessToken || (auth.data && auth.data.access_token) || undefined;
  }

  _postToken() {
    if (!this._iframe || !this._iframe.contentWindow) {
      return;
    }
    const token = this._currentToken();
    if (!token || token === this._lastToken) {
      return;
    }
    this._lastToken = token;
    this._iframe.contentWindow.postMessage(
      { type: "church_heating_auth", access_token: token },
      TARGET_ORIGIN
    );
  }

  _forceTokenRepost() {
    // Appen traff en 401 og ber om ferskt token — send alltid på nytt.
    this._lastToken = undefined;
    this._postToken();
  }

  // Home Assistant pusher hass-objektet (med access-token) hit.
  set hass(value) {
    this._hass = value;
    this._postToken();
  }

  get hass() {
    return this._hass;
  }

  set narrow(value) {
    this._narrow = value;
  }

  set route(value) {
    this._route = value;
  }
}

customElements.define("church-heating-admin-panel", ChurchHeatingAdminPanel);

// Appen ber om ferskt token ved 401 (utløpt/foreldet token).
window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) {
    return;
  }
  const msg = event.data;
  if (!msg || msg.type !== "church_heating_token_request") {
    return;
  }
  const panelEl = document.querySelector("church-heating-admin-panel");
  if (panelEl && typeof panelEl._forceTokenRepost === "function") {
    panelEl._forceTokenRepost();
  }
});
