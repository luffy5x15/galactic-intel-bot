# 🌌 Galactic Intel Bot (`@GalacticIntel_bot`)

Next-generation Telegram OSINT, Peer Intelligence, Name/Username History Tracker & Admin Studio built with **FastAPI**, **Telegram Bot API 10.5 Rich HTML**, **Hybrid MTProto (`pyrofork`)**, and a **Telegram Mini App**.

## ✨ Key Capabilities
- **Bot API 10.5 Rich HTML Engine (`sendRichMessage`):** Native `<table bordered striped compact>`, `<tg-map>`, `<tg-button-row>`, and colored buttons (`primary` / `success` / `danger`) + `copy_text`.
- **Colored Peer Picker (`/start`):** Pick Users, Bots, Groups, Forums, Channels, Contacts, or Geo Locations directly from colored ReplyKeyboard pickers.
- **Hybrid MTProto Intelligence:** Extracts Datacenter & Geo Region, Exact Channel Creation Date, Estimated User Age, Star Gifts, Personal Channel, Common Chats, Last Seen, Online/Admin counts, Sticker Sets, Privacy Flags, and HD Multi-PFPs (`/pfp`).
- **Live Change History Tracker (`/history`):** Automatically diffs and records Name, `@Username`, Bio, Phone, and PFP count changes across lookups.
- **Automated Trust & Risk Radar (`/risk`):** Scores accounts 0–100 with transparent risk signals.
- **Side-by-Side Comparison (`/compare @a @b`):** Compares two entities across age, DC, trust, and metrics.
- **Public & Admin Mini App:** Interactive OSINT Studio for all users + gated Owner Control Studio (`X-Telegram-Init-Data` HMAC-SHA256 verified).

## 🚀 Deploy on Render
1. Create a Web Service (Python runtime, free tier supported).
2. Build Command: `pip install -r requirements.txt`
3. Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
4. Set environment variables (`BOT_TOKEN`, `OWNER_ID`, `WEBHOOK_SECRET`, optional `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `SESSION_STRING`, `DATABASE_URL`).
5. Render injects `RENDER_EXTERNAL_URL`, so webhook and Mini App menu button auto-register on startup.
