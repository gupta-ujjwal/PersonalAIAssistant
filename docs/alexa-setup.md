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

---

## Step 1 — Expose your server over HTTPS

Amazon will only call an endpoint that is reachable on the public internet on
**port 443** with a **valid TLS certificate**. The assistant's web server binds
`127.0.0.1:WEBAPP_PORT` (default `8443`) and speaks plain HTTP — so you put a
tunnel or reverse proxy in front, and HTTPS terminates there.

Pick **one** of the three options below.

### Option A — ngrok (fastest; good for the first few weeks)

1. Install ngrok and create a free account at <https://ngrok.com>.
2. Add your authtoken (shown on the ngrok dashboard) once:
   ```bash
   ngrok config add-authtoken <your-authtoken>
   ```
3. **Claim your free static domain.** On the ngrok dashboard go to
   *Domains → Create Domain* — the free plan includes one static domain such as
   `your-name.ngrok-free.app`. Use a static domain so the URL does **not**
   change on restart (a rotating URL means re-entering the endpoint in the
   Alexa console every time).
4. Start the assistant (`python main.py`), then in another terminal run:
   ```bash
   ngrok http --domain=your-name.ngrok-free.app 8443
   ```
5. Your Alexa endpoint is `https://your-name.ngrok-free.app/alexa`.

ngrok provides a valid trusted certificate automatically — nothing to manage.

### Option B — Cloudflare Tunnel (free; stable with your own domain)

1. Install `cloudflared`.
2. Quick tunnel (URL rotates on restart — fine for a quick test):
   ```bash
   cloudflared tunnel --url http://localhost:8443
   ```
3. For a **stable** URL, add a domain to Cloudflare (any cheap domain) and
   create a *named tunnel* bound to a subdomain, e.g. `zarvis.example.com`:
   ```bash
   cloudflared tunnel login
   cloudflared tunnel create zarvis
   cloudflared tunnel route dns zarvis zarvis.example.com
   cloudflared tunnel run --url http://localhost:8443 zarvis
   ```
4. Your Alexa endpoint is `https://zarvis.example.com/alexa`.

### Option C — Your own domain + reverse proxy (custom URL)

If you already host on a box with a public IP and a domain:

1. Point a DNS `A`/`AAAA` record (e.g. `zarvis.example.com`) at the box.
2. Put a reverse proxy in front of `localhost:8443` and obtain a trusted
   certificate. With **Caddy** this is two lines in a `Caddyfile` (Caddy fetches
   a Let's Encrypt cert automatically):
   ```
   zarvis.example.com {
       reverse_proxy localhost:8443
   }
   ```
   With **nginx**, add a `server` block proxying `/alexa` to
   `http://127.0.0.1:8443` and install a cert via `certbot`.
3. Your Alexa endpoint is `https://zarvis.example.com/alexa`.

> Whichever option you choose, the endpoint URL you give Amazon ends in
> **`/alexa`**. Moving to AWS later is just swapping this URL in the skill
> console — no code change.

---

## Step 2 — Create the custom skill on Amazon

1. Sign in to the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask)
   (free Amazon developer account).
2. Click **Create Skill**.
   - **Skill name**: `Zarvis` (or anything).
   - **Primary locale**: your locale (e.g. English (IN) / English (US)).
   - **Type of experience**: *Other* → **Custom**.
   - **Model**: **Custom**.
   - **Hosting**: **Provision your own** (this is the self-hosted HTTPS path).
   - **Template**: *Start from Scratch*.
   - Click **Create Skill**.

3. **Set the invocation name.** In the left nav: *Build → Invocations → Skill
   Invocation Name*. It is pre-set to `zarvis` by the interaction model in the
   next step; if you change it here, keep it lowercase.

4. **Import the interaction model.** Left nav: *Build → Interaction Model →
   JSON Editor*. Replace the entire contents with
   [`alexa/interaction-model.json`](../alexa/interaction-model.json) from this
   repo, then click **Save** and **Build Model**. Wait for "Full Build
   Successful".

5. **Set the endpoint.** Left nav: *Build → Endpoint*.
   - Select **HTTPS**.
   - **Default Region**: enter your endpoint, e.g.
     `https://your-name.ngrok-free.app/alexa`.
   - **SSL certificate type** for that region — pick:
     - *"My development endpoint has a certificate from a trusted certificate
       authority"* — correct for ngrok, Cloudflare Tunnel, and Caddy/certbot
       (they all give trusted certs).
   - Click **Save Endpoints**.

6. **Copy the Skill ID.** On the skill's card (Developer Console home, or
   *Build → Endpoint* shows it too) copy the ID — it looks like
   `amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`. You'll need it for
   `ALEXA_SKILL_ID`.

The skill stays in **Development** stage — that is all you need for your own
Echo devices (the skill is automatically enabled on Echo devices signed in with
the same Amazon account as the developer console). No certification or store
publishing is required.

---

## Step 3 — Find each person's Alexa userId

The Alexa `userId` is per-skill and only appears inside a real request, so the
easiest way to get it is to make one request and read the log.

1. Make sure the assistant is running with the tunnel up and `ALEXA_SKILL_ID`
   set (but the person not yet in `ALEXA_USER_MAP`).
2. On the Echo say: *"Alexa, ask Zarvis to say hello."*
3. The server logs a line at WARNING:
   ```
   alexa: unmapped userId amzn1.ask.account.AHEXLONGSTRING…
   ```
   That `amzn1.ask.account.…` string is that person's Alexa userId.
4. Repeat on your wife's Echo (or with her Amazon account) to get the second
   userId.

---

## Step 4 — Configure and run

Add to `.env`:

```
ALEXA_USER_MAP=amzn1.ask.account.AAA:11111111,amzn1.ask.account.BBB:22222222
ALEXA_SKILL_ID=amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
ALEXA_RESPONSE_DEADLINE=7.0
```

- `amzn1.ask.account.AAA` / `…BBB` — the Alexa userIds from Step 3.
- `11111111` / `22222222` — the **Telegram** user_ids whose data each Alexa
  account should reach. (Your Telegram user_id is the `chat_id` the bot already
  uses for you; it is the same number the bot logs for your messages.)
- Multiple pairs are separated by commas or newlines.

Restart the assistant. On startup the log prints:

```
Alexa skill endpoint enabled at POST /alexa (2 mapped user(s))
```

---

## Step 5 — Try it

> "Alexa, ask Zarvis to add milk to my shopping list"
>
> "Alexa, ask Zarvis what's on my task list"
>
> "Alexa, ask Zarvis to remind me to call mom at six"

You can also open a session first — *"Alexa, open Zarvis"* — and then speak
follow-up requests without repeating "ask Zarvis".

---

## Troubleshooting

Speak to the Echo, then check the server log — every Alexa request logs a line
prefixed `alexa:`.

| Symptom | Log line | Cause / fix |
|---|---|---|
| Nothing happens | *(no `alexa:` line at all)* | Tunnel down or stale endpoint URL — check the tunnel process and the URL in the Alexa console |
| "I couldn't verify that request" | `alexa: signature verification failed` | Endpoint reached over plain HTTP, a clock skew, or a certificate problem at the tunnel |
| "I don't recognize this device" | `alexa: unmapped userId …` | Add that userId to `ALEXA_USER_MAP` (Step 3) and restart |
| "This request isn't for me" | `alexa: unknown skill id …` | `ALEXA_SKILL_ID` does not match the skill calling the endpoint — copy the ID again from the console |
| "That request looks stale" | `alexa: request timestamp outside tolerance` | The server clock is off by more than ~150s — sync it (NTP) |
| Answer lands in Telegram, not spoken | `alexa: deadline exceeded …` | Expected for slow requests — you can raise `ALEXA_RESPONSE_DEADLINE`, but only up to ~7.5s before Alexa itself times out |

To **disable** the skill entirely: remove `ALEXA_USER_MAP` from `.env` and
restart — the `/alexa` route is no longer registered. Or disable/delete the
skill in the Alexa Developer Console.
