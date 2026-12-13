# Before you chat

A **session** is one conversation with the agent. The agent can run commands, change files and contact other services on your behalf. It runs on the server, not in your browser.

## Who can see what, and what remains?

Other users don't see your sessions in their chat list. Both saved and private sessions live in the server's database. The difference is what else carapace does with the conversation.

- **Saved** (called *public* in the [session reference](sessions.md#privacy-model)) means carapace can commit a copy to your [knowledge repo](git.md). Anyone with access to that repo can read the copy, including tool calls and their results.
- **Private** keeps the conversation out of those commits and out of [long-term memory extraction](memory.md#deletion-and-privacy). If that's what you want, start private. Switching later leaves the last committed copy in the repo and its history. Memory digests can still contain material from the conversation until they're regenerated.

[Archiving a session](sessions.md#session-modes-and-controls) takes it out of the active list and tears down its sandbox. It doesn't delete the conversation. If knowledge commits are enabled, archiving a saved session also commits it to the repo.

[Sharing an artifact](artifacts.md#sharing) is a separate decision. Anyone with the public link can see that page, including later changes, while sharing is on. The link doesn't give them access to the chat.

## Why am I being asked?

Two different questions can interrupt a turn:

- **Should the agent keep going?** After a run of tool calls without you, the [autonomy limit](sessions.md#autonomy-limit) pauses the agent. Allowing a call lets it run and resets the count. It doesn't grant access to a site or a credential.
- **Should the agent have this access?** By default, a second agent, the sentinel, reviews requests that [cross the sandbox boundary](security.md#boundary-requests). It can allow them, deny them or ask you. An approval for a domain or credential holds for the rest of the command, not the whole session. For a [Git push](security.md#git-push-evaluation), you're approving the proposed update, not future pushes.

Read the whole request. A [single command](sandbox.md#declaring-needs-up-front-cgate) can ask for several things at once. For example, even for an English search the Wikipedia skill asks for both `de.wikipedia.org` and `en.wikipedia.org`. If you don't agree to the whole request, deny it.

## What happens if I leave?

Closing the tab doesn't stop the agent. Come back to the same session to read the reply or answer a request if it's [still open](sessions.md#unanswered-requests).

Cancelling stops the current turn. It doesn't undo actions the agent has already taken. If you cancelled the last turn, you can [ask the agent to continue](sessions.md#session-modes-and-controls) from the steps it finished instead of starting over.
