// Built-in modular-page chatroom widget.
//
// This script is activated for each hosting page through ChatRoom's
// get_js_page_modules() hook. Per-page state stays inside activate(), and the
// returned cleanup function owns all listeners and the WebSocket it creates.
// The socket is a checked /experiment-socket connection, and the server sends
// room traffic to members only, as directed messages.
import { leftoverLiveAfterHistory } from "./chatroom-history-merge.mjs";

export async function activate({root, config}) {
    var CONFIG       = config["chatroom_config"] || {};
    var ROOM_ID      = CONFIG.room_id;
    var CHANNEL      = CONFIG.channel;
    var SHOW_PARTS   = CONFIG.show_participants;
    var SHOW_HISTORY = CONFIG.show_history;
    var YOU_LABEL    = CONFIG.you_label || "You";
    var YOU_IN_LIST_LABEL = CONFIG.you_in_list_label || "{NAME} (you)";
    var PARTNER_LABEL = CONFIG.partner_label || "Your partner";
    var OTHER_LABEL  = CONFIG.other_label || "Another player";
    var ANONYMOUS    = CONFIG.names === "anonymous";
    var ANONYMOUS_STICKER = CONFIG.anonymous_sticker_html || "";
    var MY_ID        = String(dallinger.identity.participantId);

    var chatConnection = null;
    var leftChat       = false;
    var sendButton     = null;
    var input          = null;
    // When show_history is set, Send stays off until the first history
    // snapshot arrives (empty still counts). Live frames that race that
    // snapshot are held and appended afterwards by count, not existence.
    var historyReady   = !SHOW_HISTORY;
    var pendingLive    = [];
    // As in an anonymous GroupPrompt, the others are "Your partner" while
    // the viewer has met only one of them, and all become "Another player"
    // once a second one appears.
    var othersSeen     = new Set();

    function anonymousLabel() {
        return othersSeen.size <= 1 ? PARTNER_LABEL : OTHER_LABEL;
    }

    function noteOthers(ids) {
        var before = othersSeen.size;
        ids.forEach(function (id) {
            if (id != null && String(id) !== MY_ID) othersSeen.add(String(id));
        });
        if (ANONYMOUS && othersSeen.size !== before) {
            root.querySelectorAll(".chatroom-anonymous-name").forEach(function (el) {
                el.textContent = anonymousLabel();
            });
        }
    }

    function leaveChat() {
        if (leftChat) return;
        leftChat = true;
        if (sendButton) sendButton.disabled = true;
        if (!chatConnection) return;
        chatConnection.send(CHANNEL, {type: "leave_room", room_id: ROOM_ID});
        try {
            chatConnection.close();
        } catch (error) {
            console.warn("Could not close the chatroom connection cleanly.", error);
        }
    }

    function handleBeforeUnload() {
        leaveChat();
    }

    function sendMessage() {
        var text  = input.value.trim();
        if (!text) return;
        if (chatConnection.raw.readyState !== WebSocket.OPEN) {
            // dallinger.Socket would queue the line; keep it as a draft instead.
            sendButton.disabled = true;
            return;
        }
        chatConnection.send(CHANNEL, {type: "message", room_id: ROOM_ID, content: text});
        input.value = "";
        input.focus();
    }

    function handleKeypress(e) {
        if (e.key === "Enter") {
            sendButton.click();
            e.preventDefault();
        }
    }

    function cleanup() {
        window.removeEventListener("beforeunload", handleBeforeUnload);
        if (sendButton) {
            sendButton.removeEventListener("click", sendMessage);
        }
        if (input) {
            input.removeEventListener("keypress", handleKeypress);
        }
        leaveChat();
    }

    // The sticker HTML comes from the server (the experiment's PseudonymScheme,
    // which escapes the name); message text is only ever set as text.
    // Anonymous rooms get no pseudonyms, and a sender without one never
    // falls back to their participant ID.
    function senderLabel(senderId, pseudonym, inList) {
        if (ANONYMOUS) pseudonym = null;
        var label = document.createElement("strong");
        label.className = "chatroom-sender";
        var stickerHtml = pseudonym ? pseudonym.sticker_html : ANONYMOUS_STICKER;
        if (stickerHtml) {
            var sticker = document.createElement("span");
            sticker.className = "chatroom-sender-sticker";
            sticker.innerHTML = stickerHtml;
            label.appendChild(sticker);
        }
        if (String(senderId) === MY_ID) {
            // Own messages say "You", so the list spells out the participant's name.
            var fullName = pseudonym
                ? YOU_IN_LIST_LABEL.replace("{NAME}", function () { return pseudonym.name; })
                : YOU_LABEL;
            if (!inList && pseudonym) {
                // Screen readers hear the name, which the hidden icon can't give them.
                var shown = document.createElement("span");
                shown.setAttribute("aria-hidden", "true");
                shown.textContent = YOU_LABEL;
                var spoken = document.createElement("span");
                spoken.className = "visually-hidden";
                spoken.textContent = fullName;
                label.appendChild(shown);
                label.appendChild(spoken);
            } else {
                label.appendChild(document.createTextNode(inList ? fullName : YOU_LABEL));
            }
        } else if (pseudonym) {
            label.appendChild(document.createTextNode(pseudonym.name));
        } else {
            var name = document.createElement("span");
            name.className = "chatroom-anonymous-name";
            name.textContent = anonymousLabel();
            label.appendChild(name);
        }
        return label;
    }

    function renderMessage(msg) {
        noteOthers([msg.sender]);
        var feed    = root.querySelector("#chatroom-messages");
        var p       = document.createElement("p");
        var label   = senderLabel(msg.sender, msg.sender_pseudonym);
        var colon = document.createElement("span");
        colon.className = "visually-hidden";
        colon.textContent = ": ";
        label.appendChild(colon);
        var content = document.createElement("span");
        content.className = "chatroom-text";
        content.textContent = msg.content || "";
        p.className = "chatroom-message";
        if (String(msg.sender) === MY_ID) p.classList.add("chatroom-message--mine");
        p.appendChild(label);
        p.appendChild(content);
        feed.appendChild(p);
        feed.scrollTop = feed.scrollHeight;
    }

    function enableChat() {
        if (leftChat || !sendButton) return;
        sendButton.disabled = false;
    }

    function applyHistorySnapshot(messages) {
        messages.forEach(renderMessage);
    }

    function finishHistoryLoad(messages) {
        if (historyReady) return;
        noteOthers(messages.map(function (m) { return m.sender; }));
        applyHistorySnapshot(messages);
        leftoverLiveAfterHistory(messages, pendingLive).forEach(renderMessage);
        pendingLive = [];
        historyReady = true;
        enableChat();
    }

    function rebuildParticipantList(ids, pseudonyms) {
        var list = root.querySelector("#chatroom-participants");
        list.innerHTML = "";
        ids.forEach(function (id) {
            var li = document.createElement("li");
            li.appendChild(senderLabel(id, pseudonyms[String(id)], true));
            list.appendChild(li);
        });
    }

    try {
        sendButton = root.querySelector("#chatroom-send-btn");
        input = root.querySelector("#chatroom-chat-input");
        if (!sendButton || !input) {
            throw new Error(
                "Chatroom widget requires #chatroom-send-btn and #chatroom-chat-input."
            );
        }
        sendButton.disabled = true;

        chatConnection = dallinger.openExperimentSocket({
            scope: psynetTemplateData.websocketScope,
        });
        chatConnection.onOpen(function () {
            if (leftChat) return;
            // Sent again on every reconnect, since the server may have
            // marked this participant as having left the room.
            chatConnection.send(CHANNEL, {type: "join_room", room_id: ROOM_ID});
            if (SHOW_HISTORY && !historyReady) {
                chatConnection.send(CHANNEL, {type: "request_state", room_id: ROOM_ID});
                return;
            }
            enableChat();
        });
        chatConnection.raw.addEventListener("close", function () {
            if (!leftChat) sendButton.disabled = true;
        });
        chatConnection.onRefused(function (code, reason) {
            sendButton.disabled = true;
            console.warn("The server refused the chatroom connection: " + reason);
        });
        chatConnection.onDirect(function (msg) {
            if (leftChat) return;
            if (!msg || String(msg.room_id) !== String(ROOM_ID)) return;

            if (msg.type === "message") {
                if (!historyReady) {
                    pendingLive.push(msg);
                    return;
                }
                renderMessage(msg);
            } else if (msg.type === "occupancy_update") {
                noteOthers(msg.participants || []);
                if (SHOW_PARTS) {
                    rebuildParticipantList(msg.participants || [], msg.pseudonyms || {});
                }
            } else if (msg.type === "history") {
                if (SHOW_HISTORY) finishHistoryLoad(msg.messages || []);
            }
        });

        window.addEventListener("beforeunload", handleBeforeUnload);
        sendButton.addEventListener("click", sendMessage);
        input.addEventListener("keypress", handleKeypress);

        return async function () {
            cleanup();
        };
    } catch (error) {
        cleanup();
        throw error;
    }
}
