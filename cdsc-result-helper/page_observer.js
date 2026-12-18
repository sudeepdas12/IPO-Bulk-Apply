/**
 * Read-only network response observer for iporesult.cdsc.com.np.
 * Listens passively to CDSC's /result/check responses triggered by the user's
 * manual form submission and forwards the result payload to the helper UI.
 * Never modifies requests, never reads or solves CAPTCHAs.
 */
(function () {
  "use strict";

  const EVENT_NAME = "autopilot-cdsc-result";

  function emitResult(url, status, payload) {
    try {
      window.dispatchEvent(
        new CustomEvent(EVENT_NAME, {
          detail: { url, status, payload, ts: Date.now() },
        })
      );
    } catch (_err) {
      // Ignore dispatch errors
    }
  }

  function isResultCheckUrl(url) {
    return typeof url === "string" && url.includes("/result/check");
  }

  // Passive fetch observer
  if (typeof window.fetch === "function") {
    const origFetch = window.fetch;
    window.fetch = function (...args) {
      const req = args[0];
      const url = typeof req === "string" ? req : (req && req.url) || "";
      const promise = origFetch.apply(this, args);
      if (isResultCheckUrl(url)) {
        promise
          .then((resp) => {
            try {
              const cloned = resp.clone();
              cloned
                .json()
                .then((data) => emitResult(url, resp.status, data))
                .catch(() => {});
            } catch (_e) {}
          })
          .catch(() => {});
      }
      return promise;
    };
  }

  // Passive XMLHttpRequest observer (Angular HttpClient uses XHR)
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;

  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__apUrl = typeof url === "string" ? url : String(url || "");
    return origOpen.call(this, method, url, ...rest);
  };

  XMLHttpRequest.prototype.send = function (...args) {
    if (isResultCheckUrl(this.__apUrl)) {
      this.addEventListener("load", function () {
        try {
          const text = this.responseText || "";
          const data = JSON.parse(text);
          emitResult(this.__apUrl, this.status, data);
        } catch (_e) {}
      });
    }
    return origSend.apply(this, args);
  };
})();
