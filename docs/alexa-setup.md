# Alexa voice front-end — setup

This connects an Amazon Echo to the same Zarvis agent your Telegram bot uses.
You speak to Alexa; Amazon POSTs a signed request to a `/alexa` route on the
assistant's web server; the agent answers and Alexa speaks the reply.

```
You → Echo → Amazon cloud → https://<your-endpoint>/alexa → AIClient.chat() → SQLite
```

Voice and Telegram share one brain, one conversation history, and one set of
notes / tasks / reminders — keyed by your Telegram `user_id`.

## How it behaves

- **Single catch-all intent.** Whatever you say after "ask Zarvis to …" is
  passed verbatim to the agent — the agent's own tool-calling decides if it's a
  task, a reminder, a note, a web search, etc. There are no per-feature voice
  commands to learn.
- **~8s deadline.** Alexa hangs up if the skill is silent for ~8 seconds.
  Requests that finish within `ALEXA_RESPONSE_DEADLINE` (default 7s) are spoken
  back. Slower ones — web searches, multi-step requests — make Alexa say
  *"I've sent the full answer to your Telegram chat"*; the request keeps running
  in the background and the answer arrives in Telegram.
- **Disabled by default.** The `/alexa` route is registered only when
  `ALEXA_USER_MAP` is non-empty. Unset it and restart to fully remove the
  endpoint — that is the rollback.

## 1. Expose the server

The Alexa skill needs a public HTTPS URL. The web server binds
`127.0.0.1:WEBAPP_PORT` (default 8443) and speaks plain HTTP — put a tunnel in
front so HTTPS terminates there:

- **ngrok** — `ngrok http 8443`. Use a reserved/static domain so the URL is
  stable (a rotating URL means re-entering the endpoint in the Alexa console
  every restart).
- **Cloudflare Tunnel** — `cloudflared tunnel --url http://localhost:8443`, or a
  named tunnel on your own domain for a stable URL.

Your Alexa endpoint is then `https://<tunnel-host>/alexa`.

Migrating to AWS later is just swapping this endpoint URL in the skill console —
no code change.

## 2. Create the skill

1. Go to the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask)
   → **Create Skill**.
2. Model: **Custom**. Hosting: **Provision your own**.
3. **Build → JSON Editor**: paste the contents of
   [`alexa/interaction-model.json`](../alexa/interaction-model.json), then
   **Save** and **Build Model**. (Invocation name: `zarvis`.)
4. **Build → Endpoint**: choose **HTTPS**, set the Default Region to
   `https://<tunnel-host>/alexa`, and for the certificate type pick
   *"My development endpoint has a certificate from a trusted certificate
   authority"* (the tunnel provides one).
5. Copy the **Skill ID** (`amzn1.ask.skill.…`) from the skill's page.

## 3. Find each person's Alexa userId

The Alexa userId is per-skill and only appears in a real request. With the skill
endpoint live and `ALEXA_SKILL_ID` set but a user not yet mapped:

1. Say *"Alexa, ask Zarvis to say hello"* on the Echo.
2. The server logs `alexa: unmapped userId amzn1.ask.account.…` at WARNING — that
   string is that person's Alexa userId.

## 4. Configure and run

In `.env`:

```
ALEXA_USER_MAP=amzn1.ask.account.AAA:11111111,amzn1.ask.account.BBB:22222222
ALEXA_SKILL_ID=amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
ALEXA_RESPONSE_DEADLINE=7.0
```

`11111111` / `22222222` are the **Telegram** user_ids whose data each Alexa
account should reach. Restart the assistant — the log prints
`Alexa skill endpoint enabled at POST /alexa`.

## 5. Try it

> "Alexa, ask Zarvis to add milk to my shopping list"
>
> "Alexa, ask Zarvis what's on my task list"
>
> "Alexa, ask Zarvis to remind me to call mom at six"

## Troubleshooting

Speak to the Echo, then check the server log — every Alexa request logs a line
prefixed `alexa:`.

| Symptom | Log line | Cause |
|---|---|---|
| Nothing happens | *(no `alexa:` line at all)* | Tunnel down or stale endpoint URL — check the tunnel and the URL in the console |
| "I couldn't verify that request" | `alexa: signature verification failed` | Endpoint reached over plain HTTP, or a clock/cert problem |
| "I don't recognize this device" | `alexa: unmapped userId …` | Add that userId to `ALEXA_USER_MAP` (see step 3) |
| "This request isn't for me" | `alexa: unknown skill id …` | `ALEXA_SKILL_ID` does not match the skill calling the endpoint |
| Answer lands in Telegram, not spoken | `alexa: deadline exceeded …` | Expected for slow requests — raise `ALEXA_RESPONSE_DEADLINE` only up to ~7.5s |
