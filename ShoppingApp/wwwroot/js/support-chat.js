// The support chat widget (markup: Views/Shared/_SupportChat.cshtml).
//
// The browser talks to the support-agent service directly:
//   1. POST /api/agent/token on this site (cookie + antiforgery token) -> a 15-minute agent token,
//      kept in memory only and fetched again when it is about to expire or the agent refuses it;
//   2. POST {agentUrl}/conversations, /conversations/{id}/messages, /conversations/{id}/actions/{id}
//      with "Authorization: Bearer <token>".
// The transcript is kept in sessionStorage (per user, per tab) so the chat survives page navigation.
// Everything the agent says is shown as text, never as HTML.
(() => {
    "use strict";

    const root = document.getElementById("support-chat");
    if (!root) {
        return;
    }

    const launcher = root.querySelector(".support-chat-launcher");
    const panel = root.querySelector(".support-chat-panel");
    const closeButton = root.querySelector(".support-chat-close");
    const openKey = "supportChat:open";

    function setOpen(open) {
        panel.hidden = !open;
        launcher.setAttribute("aria-expanded", String(open));
        launcher.hidden = open;
        sessionStorage.setItem(openKey, open ? "1" : "0");
        if (open) {
            const input = root.querySelector("textarea");
            (input || closeButton).focus();
            const chatLog = root.querySelector(".support-chat-log"); // visitors have none
            if (chatLog) {
                chatLog.scrollTop = chatLog.scrollHeight;
            }
        } else {
            launcher.focus();
        }
    }

    launcher.addEventListener("click", () => setOpen(true));
    closeButton.addEventListener("click", () => setOpen(false));
    panel.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            setOpen(false);
        }
    });

    const config = document.getElementById("support-chat-config")?.dataset;
    if (!config) { // a visitor: the panel offers sign-in and the demo
        if (sessionStorage.getItem(openKey) === "1") {
            setOpen(true);
        }
        return;
    }

    // ---- Signed in: the chat ----

    const agentUrl = config.agentUrl;
    const tokenUrl = config.tokenUrl;
    const antiforgery = config.antiforgery;
    const supportUrl = config.supportUrl;
    const stateKey = `supportChat:v1:${config.userKey}`;
    const maxMessages = 100;
    const requestTimeoutMs = 120000; // a cold start plus a few model calls

    const log = root.querySelector(".support-chat-log");
    const pendingBox = root.querySelector(".support-chat-pending");
    const form = root.querySelector(".support-chat-form");
    const input = form.querySelector("textarea");
    const sendButton = form.querySelector("button[type=submit]");
    const newButton = root.querySelector(".support-chat-new");
    const greeting = log.firstElementChild.cloneNode(true);

    class ChatError extends Error {
        constructor(message, status = 0, error = "") {
            super(message);
            this.status = status;
            this.error = error;
        }
    }

    let state = loadState();
    let token = null; // { value, expiresAt } — never stored
    let busy = false;

    function emptyState() {
        return { conversationId: null, messages: [], pending: null };
    }

    function loadState() {
        try {
            const saved = JSON.parse(sessionStorage.getItem(stateKey));
            if (saved && Array.isArray(saved.messages)) {
                return { ...emptyState(), ...saved };
            }
        } catch {
            // a damaged entry: start again
        }
        return emptyState();
    }

    function saveState() {
        state.messages = state.messages.slice(-maxMessages);
        sessionStorage.setItem(stateKey, JSON.stringify(state));
    }

    // ---- Rendering ----

    function messageElement(message) {
        const element = document.createElement("div");
        element.className = `sc-msg sc-${message.role}`;
        element.textContent = message.text;
        if (message.link) {
            element.append(" ");
            const link = document.createElement("a");
            link.href = message.link.href;
            link.textContent = message.link.text;
            element.append(link);
        }
        return element;
    }

    function render() {
        log.replaceChildren(greeting.cloneNode(true), ...state.messages.map(messageElement));
        renderPending();
        renderBusy();
        scrollToEnd();
    }

    function renderPending() {
        pendingBox.replaceChildren();
        pendingBox.hidden = !state.pending;
        if (!state.pending) {
            return;
        }
        const summary = document.createElement("div");
        summary.className = "small mb-2";
        summary.textContent = state.pending.summary;
        const confirm = document.createElement("button");
        confirm.type = "button";
        confirm.className = "btn btn-success btn-sm";
        confirm.textContent = "Confirm";
        confirm.addEventListener("click", () => decide("confirm"));
        const decline = document.createElement("button");
        decline.type = "button";
        decline.className = "btn btn-outline-secondary btn-sm";
        decline.textContent = "Decline";
        decline.addEventListener("click", () => decide("decline"));
        const buttons = document.createElement("div");
        buttons.className = "d-flex gap-2";
        buttons.append(confirm, decline);
        pendingBox.append(summary, buttons);
    }

    function renderBusy() {
        sendButton.disabled = busy;
        input.disabled = busy;
        for (const button of pendingBox.querySelectorAll("button")) {
            button.disabled = busy;
        }
        log.querySelector(".sc-typing")?.remove();
        if (busy) {
            const typing = document.createElement("div");
            typing.className = "sc-msg sc-assistant sc-typing";
            typing.setAttribute("aria-label", "The assistant is typing");
            typing.append(document.createElement("span"), document.createElement("span"), document.createElement("span"));
            log.append(typing);
        }
        scrollToEnd();
    }

    function scrollToEnd() {
        log.scrollTop = log.scrollHeight;
    }

    function add(role, text, link) {
        state.messages.push(link ? { role, text, link } : { role, text });
        saveState();
        log.append(messageElement(state.messages[state.messages.length - 1]));
        scrollToEnd();
    }

    function setBusy(value) {
        busy = value;
        renderBusy();
        if (!value) {
            input.focus();
        }
    }

    // ---- Talking to the shop and the agent ----

    async function getToken(force) {
        if (!force && token && token.expiresAt - Date.now() > 60000) {
            return token.value;
        }
        let response;
        try {
            response = await fetch(tokenUrl, {
                method: "POST",
                headers: { RequestVerificationToken: antiforgery },
                credentials: "same-origin",
                redirect: "manual", // signed out: the shop redirects to its login page
            });
        } catch {
            throw new ChatError("I couldn't reach the shop. Please check your connection and try again.");
        }
        if (response.type === "opaqueredirect" || response.status === 401) {
            throw new ChatError("Your session has ended. Please sign in again to keep chatting.");
        }
        if (!response.ok) {
            throw new ChatError("I couldn't start the chat just now. Please reload the page and try again.");
        }
        const body = await response.json();
        token = { value: body.token, expiresAt: Date.parse(body.expiresAt) };
        return token.value;
    }

    async function callAgent(path, body, retried = false) {
        const bearer = await getToken(false);
        let response;
        try {
            response = await fetch(agentUrl + path, {
                method: "POST",
                headers: { Authorization: `Bearer ${bearer}`, "Content-Type": "application/json" },
                body: body === undefined ? undefined : JSON.stringify(body),
                signal: AbortSignal.timeout(requestTimeoutMs),
            });
        } catch {
            throw new ChatError("I couldn't reach the assistant. It may be waking up; please try again in a moment.");
        }
        if (response.status === 401 && !retried) {
            token = null; // expired or the shop restarted: get a new one and try once more
            await getToken(true);
            return callAgent(path, body, true);
        }
        let data = null;
        try {
            data = await response.json();
        } catch {
            // not JSON (a proxy error page): fall through to the generic message
        }
        if (!response.ok) {
            throw new ChatError(
                data?.message || "Something went wrong on our side. Please try again.",
                response.status,
                data?.error || "",
            );
        }
        return data;
    }

    async function startConversation() {
        const created = await callAgent("/conversations");
        state.conversationId = created.conversation_id;
        state.pending = null;
        saveState();
    }

    function applyTurn(turn) {
        add("assistant", turn.reply);
        state.pending = turn.pending_action ? { id: turn.pending_action.id, summary: turn.pending_action.summary } : null;
        if (turn.outcome === "escalated" && turn.escalation) {
            add("notice", `Support ticket #${turn.escalation.id} is open.`, { href: supportUrl, text: "See your tickets" });
        } else if (turn.outcome === "action_completed") {
            add("notice", "Done.", { href: window.location.pathname + window.location.search, text: "Refresh this page to see the change" });
        }
        saveState();
        renderPending();
    }

    async function send(text) {
        add("user", text);
        setBusy(true);
        try {
            if (!state.conversationId) {
                await startConversation();
            }
            let turn;
            try {
                turn = await callAgent(`/conversations/${state.conversationId}/messages`, { message: text });
            } catch (error) {
                if (error.error !== "ConversationNotFound" && error.error !== "ConversationTooLong") {
                    throw error;
                }
                // The agent forgot the conversation (it expired or the service restarted) or it is full.
                add("notice", error.error === "ConversationTooLong"
                    ? "That conversation reached its length limit, so I've started a new one."
                    : "That conversation had expired, so I've started a new one.");
                await startConversation();
                turn = await callAgent(`/conversations/${state.conversationId}/messages`, { message: text });
            }
            applyTurn(turn);
        } catch (error) {
            add("notice", error instanceof ChatError ? error.message : "Something went wrong. Please try again.");
        } finally {
            setBusy(false);
        }
    }

    async function decide(decision) {
        const pending = state.pending;
        if (!pending || busy || !state.conversationId) {
            return;
        }
        add("user", decision === "confirm" ? `Confirm: ${pending.summary}` : "Decline");
        state.pending = null;
        saveState();
        renderPending();
        setBusy(true);
        try {
            const turn = await callAgent(
                `/conversations/${state.conversationId}/actions/${encodeURIComponent(pending.id)}`,
                { decision },
            );
            applyTurn(turn);
        } catch (error) {
            if (error.error === "ActionNotPending" || error.error === "ConversationNotFound") {
                add("notice", "That request is no longer waiting for an answer, so nothing was done. Ask again if you still want it.");
            } else {
                // e.g. a network error: the proposal may still stand, so offer the buttons again.
                state.pending = pending;
                saveState();
                renderPending();
                add("notice", error instanceof ChatError ? error.message : "Something went wrong. Please try again.");
            }
        } finally {
            setBusy(false);
        }
    }

    // ---- Wiring ----

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        const text = input.value.trim();
        if (!text || busy) {
            return;
        }
        input.value = "";
        send(text);
    });

    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            form.requestSubmit();
        }
    });

    newButton.addEventListener("click", () => {
        if (busy) {
            return;
        }
        state = emptyState();
        saveState();
        render();
        input.focus();
    });

    render();
    if (sessionStorage.getItem(openKey) === "1") {
        setOpen(true);
    }
})();
