# Your first chat

Open the carapace address you were given and sign in with your username and password. A **session** is one conversation with the agent. Start a new one for a different task, or come back to the same one to ask a follow-up.

## Start a session

In the sidebar, click **+** (**New session**). If you want a private session, open the arrow next to **+** first and switch **Saved** to **Private**.

Other users don't see your sessions in their chat list. **Saved** means carapace can also commit a copy of the conversation to your knowledge repo. Anyone with access to that repo can read the copy. **Private** keeps the conversation out of those commits, not out of the server's database. Switching to private later doesn't remove existing copies. See [Session privacy](sessions.md#privacy-model).

Type a message and press **Enter** or click the send button. For example:

> Look up Ada Lovelace on English Wikipedia and tell me what she wrote about the Analytical Engine. Include a link.

## Answer an approval

The agent runs commands in a [sandbox](sandbox.md#execution-model). If a command needs access to a site, carapace may ask you to decide in the chat. Not every request needs your answer.

Read the whole request. For example, the Wikipedia skill can ask for both `de.wikipedia.org` and `en.wikipedia.org` even for an English search. Choose **Allow** if you agree to the access shown. Otherwise choose **Deny**. If you want to tell the agent why, use **Add note** before you deny the request. See [what the sentinel reviews](security.md#boundary-requests).

## Stop or come back later

To stop the agent, click the square stop button next to the message box. This cancels the current turn. It doesn't undo actions the agent has already taken.

Closing the tab doesn't stop the agent. Open the session from the sidebar to read the reply, answer a pending request or send another message. After a cancellation, choose **Continue from the finished steps** on the error row to pick up where the agent stopped. See [Session controls](sessions.md#session-modes-and-controls).
