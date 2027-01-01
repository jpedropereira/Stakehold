// Pedro's chat panel (PD-25, docs/chat-ui.md). Without this file "Ask Pedro" is a link to /pedro
// and the composer is a plain form post, so everything still works. With it:
//
// - "Ask Pedro" toggles the side panel, remembered across pages in the stakehold_pedro cookie
//   (base.html reads it, so an open panel is in the first paint). A modified click still opens
//   /pedro in a new tab. On a phone the panel fills the screen, and the header and page are
//   made inert while it's open, so Tab can't wander into what the user can't see.
// - The composer posts with fetch and reads the answer as it streams (SSE). Every event carries
//   a fragment the server rendered and escaped; this file only puts each in place, by name. It
//   never builds markup from text, model text above all.
// - Enter sends, Shift+Enter is a new line, and nothing is sent mid-IME composition. Stop aborts
//   the fetch, which agent records as an aborted run, and marks the answer incomplete.
(function () {
  const COOKIE = "stakehold_pedro";
  const PHONE = window.matchMedia("(max-width: 600px)");

  const panel = () => document.getElementById("pedro-panel");
  const toggle = () => document.querySelector("[data-pedro-toggle]");
  let streaming = null; // the run in progress, if any: { form, controller, typed, suggestion }
  let focusOnLoad = false; // the user just opened the panel: focus its body when it arrives

  // --- open and close ---------------------------------------------------------------------

  function setCookie(open) {
    const secure = location.protocol === "https:" ? "; Secure" : "";
    const life = open ? "; Max-Age=31536000" : "; Max-Age=0";
    document.cookie = COOKIE + "=" + (open ? "open" : "") + "; Path=/; SameSite=Lax" + life + secure;
  }

  function isOpen() {
    const el = panel();
    return Boolean(el && !el.hidden);
  }

  function setInert() {
    const inert = isOpen() && PHONE.matches;
    document.querySelectorAll(".site-header, #main").forEach(function (el) {
      el.inert = inert;
    });
  }

  // The composer, or when the body has none: Try again (Pedro unavailable) or the settings link
  // (Pedro off).
  function focusInput() {
    const find = (selector) => document.querySelector("[data-pedro-body] " + selector);
    const target = find("[data-pedro-input]") || find(".pedro-notice .btn") || find(".pedro-consent:last-of-type a");
    if (target) {
      target.focus();
    }
  }

  // Fetches the panel's body, unless it's there or on its way (htmx marks the panel while it
  // fetches). So each opening retries a load that failed, and one that worked is kept.
  function load() {
    const el = panel();
    if (window.htmx && !el.querySelector("[data-pedro-body]") && !el.classList.contains("htmx-request")) {
      showLoadFailed(false);
      window.htmx.trigger(el, "pedro-open");
    }
  }

  function showLoadFailed(failed) {
    const el = panel();
    const loading = el.querySelector("[data-pedro-loading]");
    if (loading) {
      loading.hidden = failed;
      const copy = el.querySelector("[data-pedro-load-failed]").content.cloneNode(true);
      el.querySelector("[data-pedro-load-slot]").replaceChildren(...(failed ? [copy] : []));
    }
  }

  function open() {
    const el = panel();
    el.hidden = false;
    toggle().setAttribute("aria-expanded", "true");
    document.body.classList.add("pedro-open");
    setCookie(true);
    setInert();
    // Focus goes to the close button until the body arrives, then to the composer.
    focusOnLoad = !el.querySelector("[data-pedro-body]");
    load();
    if (focusOnLoad) {
      el.querySelector("[data-pedro-close]").focus();
    } else {
      focusInput();
    }
  }

  function close() {
    const el = panel();
    el.hidden = true;
    focusOnLoad = false;
    toggle().setAttribute("aria-expanded", "false");
    document.body.classList.remove("pedro-open");
    setCookie(false);
    setInert();
    toggle().focus();
  }

  document.addEventListener("click", function (event) {
    const link = event.target.closest("[data-pedro-toggle]");
    if (link && panel()) {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return; // the link's own behaviour: /pedro in a new tab or window
      }
      event.preventDefault();
      isOpen() ? close() : open();
      return;
    }
    if (event.target.closest("[data-pedro-close]") && panel()) {
      close();
    }
    if (event.target.closest("[data-pedro-reload]") && panel()) {
      // This button is about to hide, so focus moves to one that stays.
      focusOnLoad = true;
      load();
      panel().querySelector("[data-pedro-close]").focus();
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !event.isComposing && isOpen() && panel().contains(document.activeElement)) {
      close();
    }
  });

  PHONE.addEventListener("change", setInert);

  // --- the panel's body -------------------------------------------------------------------

  // The page context is the page the panel sits on, read at send time, so a section swap that
  // pushed a new URL (UX-10) is reflected. On /pedro the form's own `page` (its `from`) stays.
  function refreshPage(scope) {
    if (!panel() || !panel().contains(scope)) {
      return;
    }
    scope.querySelectorAll("[data-pedro-page]").forEach(function (input) {
      input.value = location.pathname + location.search;
    });
  }

  // The log opens at its latest message, as a chat does.
  function scrollToLatest(scope) {
    scope.querySelectorAll("[data-pedro-log]").forEach(function (log) {
      log.scrollTop = log.scrollHeight;
    });
  }

  // event.target is the panel when its contents were swapped (a load, Try again), and the new
  // body when the body itself was (New chat). event.detail.target would then be the old body.
  document.addEventListener("htmx:afterSwap", function (event) {
    const el = document.querySelector("[data-pedro-body]");
    if (!el || (event.target !== el && event.target !== panel())) {
      return;
    }
    // New chat or Try again replaced the body under a streaming answer: end it, or it would
    // block the new body's Send with no Stop to press.
    if (streaming && !streaming.form.isConnected) {
      streaming.controller.abort();
      streaming = null;
    }
    refreshPage(el);
    scrollToLatest(el);
    // Only when the user asked for this body: they opened the panel, or pressed a button in it.
    // A panel left open loads by itself on every page, and must not take focus from it.
    const byItself = event.detail.requestConfig.elt === panel();
    if ((!byItself || focusOnLoad) && (!panel() || isOpen())) {
      focusOnLoad = false;
      focusInput();
    }
  });

  // A request htmx couldn't complete, or an error the app didn't render (htmx-error-swap.js
  // swaps those it did): the first load says so in place, any other above the composer.
  function requestFailed(event) {
    const target = event.detail.target;
    if (!target || (target.id !== "pedro-panel" && target.id !== "pedro-panel-body")) {
      return;
    }
    const form = target.querySelector("[data-pedro-form]");
    if (form) {
      showFailed(form);
    } else if (panel()) {
      showLoadFailed(true);
      // Pressed Try again, or just opened: the button to press is the one that just appeared.
      const retry = panel().querySelector("[data-pedro-reload]");
      if (focusOnLoad && retry) {
        focusOnLoad = false;
        retry.focus();
      }
    }
  }

  document.addEventListener("htmx:responseError", requestFailed);
  document.addEventListener("htmx:sendError", requestFailed);

  // --- sending ----------------------------------------------------------------------------

  function body(form) {
    return form.closest("[data-pedro-body]");
  }

  function part(form, name) {
    return body(form).querySelector("[data-pedro-" + name + "]");
  }

  function showStop(form, on) {
    part(form, "send").hidden = on;
    part(form, "stop").hidden = !on;
  }

  function nearBottom(log) {
    return log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  }

  // Replaces the streaming message, or adds one if none is streaming yet.
  function putAnswer(form, html) {
    const log = part(form, "log");
    const follow = nearBottom(log);
    const live = log.querySelector("#pedro-live");
    if (live) {
      live.outerHTML = html;
    } else {
      log.insertAdjacentHTML("beforeend", html);
    }
    if (follow) {
      log.scrollTop = log.scrollHeight;
    }
  }

  let retrySuggestion = null;

  const handlers = {
    conversation: function (form, data) {
      part(form, "conversation").value = data;
    },
    user: function (form, data, run) {
      const log = part(form, "log");
      log.querySelectorAll(".pedro-greeting").forEach((el) => el.remove());
      body(form).querySelectorAll(".pedro-suggestions").forEach((el) => el.remove());
      log.insertAdjacentHTML("beforeend", data);
      log.scrollTop = log.scrollHeight;
      // Only the text that was sent: a suggestion leaves the user's own draft alone, and so
      // does a message they've since typed over.
      if (part(form, "input").value === run.typed) {
        part(form, "input").value = "";
      }
    },
    answer: putAnswer,
    done: putAnswer,
    status: function (form, data) {
      part(form, "status").innerHTML = data;
    },
    notice: function (form, data, run) {
      // Try again repeats what failed. A typed message is still in the textarea; a suggestion
      // isn't, so it's kept here.
      retrySuggestion = run.suggestion;
      part(form, "notice").innerHTML = data;
    },
    announce: function (form, data) {
      part(form, "announce").textContent = data;
    },
  };

  // SSE framing: frames end with a blank line; a frame's data lines are joined with newlines.
  function dispatch(run, frame) {
    let name = "message";
    const data = [];
    frame.split("\n").forEach(function (line) {
      if (line.startsWith("event: ")) {
        name = line.slice(7);
      } else if (line.startsWith("data: ")) {
        data.push(line.slice(6));
      } else if (line === "data:") {
        data.push("");
      }
    });
    if (handlers[name]) {
      handlers[name](run.form, data.join("\n"), run);
    }
    return name;
  }

  function showFailed(form) {
    const template = document.getElementById("request-failed-banner");
    if (template) {
      part(form, "notice").replaceChildren(template.content.cloneNode(true));
    }
  }

  // The stream ended without `done` (Stop, or a dropped connection): what arrived stays,
  // marked incomplete. The note's copy is the panel's <template>, not this file's.
  function markStopped(form) {
    const live = part(form, "log").querySelector("#pedro-live");
    const note = body(form).querySelector("[data-pedro-stopped]");
    if (live && note) {
      live.removeAttribute("id");
      live.removeAttribute("aria-busy");
      live.appendChild(note.content.cloneNode(true));
      part(form, "announce").textContent = "Pedro's answer is incomplete.";
    }
    part(form, "status").textContent = "";
  }

  async function send(form, submitter) {
    if (streaming) {
      return; // agent allows one answer at a time per conversation
    }
    refreshPage(form);
    const data = new FormData(form, submitter);
    if (submitter && submitter.closest("[data-pedro-notice]") && retrySuggestion) {
      data.set("suggestion", retrySuggestion);
    }
    if (!String(data.get("message") || "").trim() && !data.get("suggestion")) {
      part(form, "input").focus();
      return;
    }
    const controller = new AbortController();
    const suggestion = data.get("suggestion");
    const run = { form, controller, suggestion, typed: suggestion ? null : data.get("message") };
    streaming = run;
    retrySuggestion = null;
    showStop(form, true);
    part(form, "notice").replaceChildren();
    let ended = false;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new URLSearchParams(data),
        headers: { Accept: "text/event-stream" },
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (response.redirected) {
        // The session ended: the post was sent on to the login page.
        ended = true;
        location.assign(response.url);
        return;
      }
      const type = response.headers.get("Content-Type") || "";
      if (!response.ok || !response.body || !type.startsWith("text/event-stream")) {
        showFailed(form);
        ended = true;
        return;
      }
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        buffer += value.replace(/\r\n?/g, "\n");
        let end;
        while ((end = buffer.indexOf("\n\n")) !== -1) {
          const name = dispatch(run, buffer.slice(0, end));
          buffer = buffer.slice(end + 2);
          if (name === "done" || name === "notice") {
            ended = true;
          }
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        showFailed(form);
      }
    } finally {
      if (!ended) {
        markStopped(form);
      }
      if (streaming === run) {
        streaming = null;
      }
      showStop(form, false);
    }
  }

  document.addEventListener("submit", function (event) {
    const form = event.target.closest("[data-pedro-form]");
    if (!form || !window.fetch || !window.TextDecoderStream) {
      return; // a plain post: the whole answer arrives as one page
    }
    event.preventDefault();
    send(form, event.submitter);
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-pedro-stop]") && streaming) {
      streaming.controller.abort();
    }
  });

  document.addEventListener("keydown", function (event) {
    const input = event.target.closest && event.target.closest("[data-pedro-input]");
    if (input && event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      input.form.requestSubmit();
    }
  });

  // An open panel from the cookie: base.html laid the page out for it already.
  if (isOpen()) {
    setInert();
  }
})();
