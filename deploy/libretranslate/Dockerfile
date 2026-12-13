# LibreTranslate for Feeds, sized for a free Hugging Face Space (Docker,
# CPU basic). Loads only the languages Feeds needs, so it starts quickly and
# fits in memory. See README.md next to this file.
FROM libretranslate/libretranslate:latest

# Languages to translate from (English is the target). Add codes as needed.
ENV LT_LOAD_ONLY=en,fr,es,de,it,pt,nl
# Hugging Face Spaces expect the app on port 7860.
ENV LT_PORT=7860
ENV LT_HOST=0.0.0.0
# A public endpoint: limit requests per minute per client so strangers
# can't use it up. Feeds sends a few batched requests per scheduled run.
ENV LT_REQ_LIMIT=60
ENV LT_CHAR_LIMIT=20000
ENV LT_DISABLE_WEB_UI=true
EXPOSE 7860
