# Digest without AI

A script that collects headlines from RSS feeds plus the weather in Iași (Open-Meteo) and builds
one swipeable stack of cards (`docs/index.html`) and an events calendar (`docs/calendar.html`). It uses no AI and no tokens.
Each run adds its new cards on top of the stack; older cards stay for 72 hours (`keep_hours`), then drop off. The state lives in `docs/stream.json`.
The morning batch runs before 11:00 Romania time, the midday batch after.
Interface text is in English; each card's text stays in the language of its source.

## Run locally
    python3 digest.py --edition auto --out docs     # or: morning | midday | all; then open docs/index.html
    DIGEST_DEBUG=VERBOSE python3 digest.py ...       # VERBOSE | INFO | WARN | ERROR | OFF

## Free and automatic on GitHub
1. Create a new public repo and upload these files (never upload your Instagram export or other personal data).
2. Settings > Pages > Source: "Deploy from a branch", branch `main`, folder `/docs`.
3. Actions > Digest > Run workflow (once, manually), so the pages appear.
4. Your page lives at `https://<username>.github.io/<repo>/`. Add it to your phone's home screen.

## What you can edit
`feeds.json`: sources, number of cards per category, maximum age of items, topic rotation.
If a feed is broken, the other cards still appear and the missing source is listed on the last card.
