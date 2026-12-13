---
title: Feeds Translate
emoji: 🔤
colorFrom: gray
colorTo: blue
sdk: gradio
app_file: app.py
pinned: false
license: mit
short_description: Free offline translation into English for the Feeds site
---

# Feeds Translate

A small translation service for the Feeds news site. It translates text into
English with Argos Translate (the open-source engine LibreTranslate uses), on
the CPU, with no AI chat model and no outside service.

It answers LibreTranslate's own request format, so the Feeds site only needs
`LIBRETRANSLATE_URL=https://<this-space>.hf.space`:

    POST /translate
    {"q": "Bonjour" | ["Bonjour", "Merci"], "source": "fr" | "auto",
     "target": "en", "format": "text", "api_key": "<optional>"}
    -> {"translatedText": "Hello" | ["Hello", "Thank you"]}

    GET /languages   -> the languages it can translate from

If the Space has a secret named `API_KEY`, requests must send it as `api_key`.

It runs on ZeroGPU only because that is the one Space hardware free accounts may
use; it never asks for a GPU, so it uses no GPU quota.

## Creating it

Needs a Hugging Face account that is PRO, or free with a verified email and at
least 30 days old (free accounts may host 2 ZeroGPU Spaces).

    hf auth login
    hf repos create <you>/feeds-translate --type space --space-sdk gradio --flavor zero-a10g --public
    hf upload <you>/feeds-translate deploy/translate-space . --repo-type space

Then set `LIBRETRANSLATE_URL=https://<you>-feeds-translate.hf.space` on Vercel.
