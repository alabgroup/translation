# Plan: run Passage in the cloud, so janetlee.me/passage works without the Mac

*Drafted 2026-12-21. Prices are third-party figures from December 2026: verify them before you commit.*

## Recommendation

Run Passage on an **on-demand GPU at Modal**, switched on for services and
rehearsals and off the rest of the week. Audio reaches it from **any browser**
(a laptop at the booth, or a tab playing YouTube for testing), and later
straight from OBS. janetlee.me/passage points at a fixed Modal address, so the
temporary-tunnel handoff that left the page stuck on "not live" goes away. The Mac
stays as the fallback.

**Confidence: 7/10.** Text is already fast enough on a CPU. The open question is
the spoken voice: on 4 shared CPUs it ran ~11 s behind and skipped 25–39% of
sentences. A GPU should fix that, but it has not been measured yet. Step 1
measures it before anything else is built.

## Why this option

| | Modal GPU, on demand (recommended) | Hetzner CPU server, always on | Mac + tunnel (today) |
|---|---|---|---|
| Monthly cost | ~$10 for ~12 h of use, likely covered by the $30/month free credit. *TBD — verify.* | €138.49 + VAT (CCX33, 8 dedicated vCPU) | Free |
| Voice keeps up | Probably (GPU). *To measure in step 1.* | Unproven; 4 shared vCPU did not keep up | Unmeasured |
| Works without the Mac | Yes | Yes | No |
| Fixed web address | Yes | Yes | No: changes every start |
| Work to run it | Start it before the service (a button or one command) | None | Mac on, script running |

Based on the use: about 2–3 hours per Sunday, plus rehearsals. An always-on server
is idle about 98% of the time.

## A decision only church leadership can make

The README promises that **no audio leaves the computer**. In the cloud, the sermon
audio and its text go to Modal's servers while they're being processed. Nothing
needs to be stored there, and the sermon is already public as a podcast. Even so,
leadership should agree to the change before it goes live.

## How it fits together

```
booth laptop (browser)  ─┐
  or OBS (SRT stream)     ├─▶  Modal GPU: Whisper → Argos → Kokoro voice ─▶  listener phones
YouTube tab (testing)   ─┘         │                                        (via janetlee.me/passage)
                                   └─▶ /display overlay for OBS, control page (PIN-protected)
```

## Steps

1. **Measure on a GPU first (1 day).** Deploy the existing pipeline to Modal and
   replay the 2026-12-06 sermon test (10:00–20:00). Pass if the voice skips under
   5% of sentences and starts within ~6 s of each sentence ending. If it fails,
   stop and rethink before building anything else.
2. **Browser audio input (1–2 days).** A PIN-protected "Send audio" page that
   streams a microphone, or a Chrome tab's audio, to the server. This is how you
   test with a YouTube video from anywhere.
3. **Point the website at it (½ day).** Put the Modal address in `backend.json`,
   with a start/stop control. The server switches itself off after about 30
   minutes of silence, so a forgotten shutdown costs very little.
4. **OBS feed (1 day).** Send the booth's audio straight to the server over SRT
   (OBS: Settings → Stream → Custom), so nobody needs to keep a browser tab open.
5. **Merge the spoken-voice prototype into `main`.** It is on
   `audio-out-prototype` and is missing this week's fixes: the Chinese terms,
   8-second lines and rejoining "..." sentences. It also crashes as it exits.
6. **Update the Sunday runbook.** How to start it, check it, and fall back to the Mac.

About 5–6 working days in all. Not on Sundays.

## Risks

- **Start-up time:** loading the models takes a minute or two. Start it 10
  minutes early; the runbook will say so.
- **Tab-audio capture** works in desktop Chrome and Edge, not Safari or phones.
  Phones can still send their microphone.
- **Prices change:** Hetzner's prices more than doubled in June 2026. Check
  Modal's own pricing page before relying on the numbers here.

## Sources

- Hetzner CCX prices after the June 2026 increase: [trackvps.com](https://trackvps.com/hetzner-cloud-pricing), [northflank.com](https://northflank.com/blog/hetzner-cloud-server-price-increases)
- Modal GPU rates and free credit: [continuumcode.ai](https://continuumcode.ai/guides/modal-pricing/), [hostfleet.net](https://www.hostfleet.net/modal-pricing-guide-2026/)
- Sending OBS audio over SRT: [OBS wiki](https://obsproject.com/wiki/Streaming-With-SRT-Or-RIST-Protocols), [MediaMTX](https://github.com/bluenviron/mediamtx)
