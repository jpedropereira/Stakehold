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
  let streaming = null; // the AbortController of the answer streaming, if any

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

  function focusInput() {
    const input = panel() && panel().querySelector("[data-pedro-input]");
    if (input) {
      input.focus();
    }
  }

  function open() {
    const el = panel();
    el.hidden = false;
    toggle().setAttribute("aria-expanded", "true");
    document.body.classList.add("pedro-open");
    setCookie(true);
    setInert();
    // The body loads on first open (hx-trigger "pedro-open once"); focus follows it there.
    if (window.htmx) {
      window.htmx.trigger(el, "pedro-open");
    }
    focusInput();
  }

  function close() {
    const el = panel();
    el.hidden = true;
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

  document.addEventListener("htmx:afterSwap", function (event) {
    const el = panel();
    if (el && el.contains(event.detail.target) && isOpen()) {
      refreshPage(el);
      scrollToLatest(el);
      focusInput();
    }
  });

  // --- sending ----------------------------------------------------------------------------

  function body(form) {
    return form.closest("[data-pedro-body]");
  }

  function part(form, name) {
    return body(form).querySelector("[data-pedro-" + name + "]");
  }

  function setStreaming(form, controller) {
    streaming = controller;
    part(form, "send").hidden = Boolean(controller);
    part(form, "stop").hidden = !controller;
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

  const handlers = {
    conversation: function (form, data) {
      part(form, "conversation").value = data;
    },
    user: function (form, data) {
      const log = part(form, "log");
      log.querySelectorAll(".pedro-greeting").forEach((el) => el.remove());
      body(form).querySelectorAll(".pedro-suggestions").forEach((el) => el.remove());
      log.insertAdjacentHTML("beforeend", data);
      log.scrollTop = log.scrollHeight;
      part(form, "input").value = "";
    },
    answer: putAnswer,
    done: putAnswer,
    status: function (form, data) {
      part(form, "status").innerHTML = data;
    },
    notice: function (form, data) {
      part(form, "notice").innerHTML = data;
    },
    announce: function (form, data) {
      part(form, "announce").textContent = data;
    },
  };

  // SSE framing: frames end with a blank line; a frame's data lines are joined with newlines.
  function dispatch(form, frame) {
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
      handlers[name](form, data.join("\n"));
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
    if (!String(data.get("message") || "").trim() && !data.get("suggestion")) {
      part(form, "input").focus();
      return;
    }
    const controller = new AbortController();
    setStreaming(form, controller);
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
      if (!response.ok || !response.body) {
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
          const name = dispatch(form, buffer.slice(0, end));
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
      setStreaming(form, null);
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
      streaming.abort();
    }
  });

  document.addEventListener("keydown", function (event) {
    const input = event.target.closest && event.target.closest("[data-pedro-input]");
    if (input && event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      input.form.requestSubmit();
    }
  });

  // An open panel from the cookie: the page is laid out for it from the first paint.
  if (isOpen()) {
    document.body.classList.add("pedro-open");
    setInert();
  }
})();
