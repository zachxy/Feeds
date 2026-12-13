---
title: Feeds LibreTranslate
emoji: 🌐
colorFrom: gray
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# LibreTranslate for Feeds

A free, self-hosted translation server (open source, no AI, no per-character
fees) for the Feeds site's "translate into English" feature.

## Run it free on Hugging Face Spaces

1. Sign in at huggingface.co (free account) and create a **New Space**:
   any name (for example `feeds-translate`), SDK **Docker**, hardware
   **CPU basic (free)**, visibility **Public**.
2. Upload the two files in this folder (`Dockerfile` and this `README.md`)
   to the Space, or push them with git.
3. Wait for the build (a few minutes: it downloads the language models).
   The address is `https://<your-name>-<space-name>.hf.space`. Opening
   `https://<...>.hf.space/languages` should list the languages.
4. Give Feeds that address as `LIBRETRANSLATE_URL` (Vercel → Settings →
   Environment Variables), and redeploy.

A free Space sleeps after a couple of days with no requests and wakes on the
next one (the first translation after a sleep can take a minute). Feeds'
scheduled runs normally keep it awake.

## Or run it on any computer or server

    docker run -d -p 5000:5000 libretranslate/libretranslate --load-only en,fr,es,de

and set `LIBRETRANSLATE_URL=http://<that machine>:5000`. The Feeds site
must be able to reach it over the internet, so a laptop at home won't do
for the live site.
