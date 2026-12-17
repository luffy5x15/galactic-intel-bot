import json
from typing import Any
import httpx

try:
    import h2 as _h2  # noqa: F401
    _HAS_H2 = True
except ImportError:
    _HAS_H2 = False


class BotApiClient:
    """Async Telegram Bot API 10.5 client with HTTP/2 keep-alive & Rich HTML fallback."""

    def __init__(self, token: str):
        self.token = token
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.file_url = f"https://api.telegram.org/file/bot{token}"
        self._client = httpx.AsyncClient(
            http2=_HAS_H2,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
            timeout=httpx.Timeout(20.0, connect=10.0),
        )

    async def send_chat_action(self, chat_id: int | str, action: str = "typing", message_thread_id: int | None = None) -> None:
        try:
            await self.call("sendChatAction", {"chat_id": chat_id, "action": action, "message_thread_id": message_thread_id})
        except Exception:
            pass

    async def close(self) -> None:
        await self._client.aclose()

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.token:
            return {"ok": False, "description": "BOT_TOKEN not configured"}
        clean = {k: v for k, v in (payload or {}).items() if v is not None}
        resp = await self._client.post(f"{self.base_url}/{method}", json=clean)
        try:
            return resp.json()
        except Exception:
            return {"ok": False, "error_code": resp.status_code, "description": resp.text[:300]}

    async def _post_rich(
        self,
        method: str,
        payload: dict[str, Any],
        media_items: list[tuple[str, bytes, str, str]] | None = None,
    ) -> dict[str, Any]:
        """Post sendRichMessage or editMessageText with optional attached Rich Media."""
        clean = {k: v for k, v in payload.items() if v is not None}
        if not media_items:
            return await self.call(method, clean)
        if not self.token:
            return {"ok": False, "description": "BOT_TOKEN not configured"}

        rich_obj = dict(clean.get("rich_message") or {})
        rich_media = []
        files: dict[str, tuple[str, bytes, str]] = {}
        for attach_id, blob, fname, media_kind in media_items:
            mtype = "video" if media_kind == "video" else "photo"
            mime = "video/mp4" if mtype == "video" else "image/jpeg"
            rich_media.append({"id": attach_id, "media": {"type": mtype, "media": f"attach://{attach_id}"}})
            files[attach_id] = (fname, blob, mime)
        rich_obj["media"] = rich_media
        clean["rich_message"] = rich_obj

        form_data = {
            k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v))
            for k, v in clean.items()
        }
        resp = await self._client.post(f"{self.base_url}/{method}", data=form_data, files=files)
        try:
            return resp.json()
        except Exception:
            return {"ok": False, "error_code": resp.status_code, "description": resp.text[:300]}

    async def send_rich_message(
        self,
        chat_id: int | str | None,
        html_body: str,
        fallback_html: str,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        ephemeral_params: dict[str, Any] | None = None,
        media_items: list[tuple[str, bytes, str, str]] | None = None,
        html_no_media: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "rich_message": {"html": html_body},
            "reply_markup": reply_markup,
            "message_thread_id": message_thread_id,
            "ephemeral_message_parameters": ephemeral_params,
        }
        if chat_id is not None:
            payload["chat_id"] = chat_id
        if reply_to_message_id and not ephemeral_params:
            payload["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}

        res = await self._post_rich("sendRichMessage", payload, media_items=media_items)
        if res.get("ok"):
            return res

        # Retry without ephemeral if client/context rejected ephemeral delivery
        if ephemeral_params and chat_id is not None:
            payload.pop("ephemeral_message_parameters", None)
            if reply_to_message_id:
                payload["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            res = await self._post_rich("sendRichMessage", payload, media_items=media_items)
            if res.get("ok"):
                return res

        # Retry without embedded media if Telegram rejected the media payload
        if media_items and html_no_media:
            payload["rich_message"] = {"html": html_no_media}
            res = await self._post_rich("sendRichMessage", payload, media_items=None)
            if res.get("ok"):
                return res

        # Fallback to classic HTML sendMessage if rich HTML was rejected
        if chat_id is not None:
            return await self.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": fallback_html,
                    "parse_mode": "HTML",
                    "link_preview_options": {"is_disabled": True},
                    "reply_markup": reply_markup,
                    "message_thread_id": message_thread_id,
                    "reply_parameters": (
                        {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
                        if reply_to_message_id
                        else None
                    ),
                },
            )
        return res

    async def edit_rich_message(
        self,
        chat_id: int | str,
        message_id: int,
        html_body: str,
        reply_markup: dict[str, Any] | None = None,
        media_items: list[tuple[str, bytes, str, str]] | None = None,
    ) -> dict[str, Any]:
        """Update a Rich HTML message (and its embedded media carousel) in place."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "rich_message": {"html": html_body},
            "reply_markup": reply_markup,
        }
        return await self._post_rich("editMessageText", payload, media_items=media_items)

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        parse_mode: str = "HTML",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        ephemeral_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": reply_markup,
            "message_thread_id": message_thread_id,
            "ephemeral_message_parameters": ephemeral_params,
        }
        if reply_to_message_id and not ephemeral_params:
            payload["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
        res = await self.call("sendMessage", payload)
        if not res.get("ok") and ephemeral_params:
            payload.pop("ephemeral_message_parameters", None)
            if reply_to_message_id:
                payload["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            res = await self.call("sendMessage", payload)
        return res

    async def send_photo_bytes(self, chat_id: int | str, photo_bytes: bytes, caption: str = "", filename: str = "pfp.jpg") -> dict[str, Any]:
        files = {"photo": (filename, photo_bytes, "image/jpeg")}
        data = {"chat_id": str(chat_id), "caption": caption, "parse_mode": "HTML"}
        resp = await self._client.post(f"{self.base_url}/sendPhoto", data=data, files=files)
        return resp.json()

    async def send_document_bytes(
        self,
        chat_id: int | str,
        doc_bytes: bytes,
        filename: str,
        caption: str = "",
        mime_type: str = "text/vcard",
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption
            data["parse_mode"] = "HTML"
        if reply_to_message_id:
            data["reply_parameters"] = json.dumps({"message_id": reply_to_message_id, "allow_sending_without_reply": True})
        files = {"document": (filename, doc_bytes, mime_type)}
        resp = await self._client.post(f"{self.base_url}/sendDocument", data=data, files=files)
        try:
            return resp.json()
        except Exception:
            return {"ok": False, "error_code": resp.status_code, "description": resp.text[:300]}

    async def send_animation(
        self,
        chat_id: int | str,
        animation: bytes | str,
        caption: str = "",
        filename: str = "hero_welcome.mp4",
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Send an animation by cached Telegram file_id (str) or raw MP4/GIF bytes."""
        if not self.token:
            return {"ok": False, "description": "BOT_TOKEN not configured"}
        if isinstance(animation, str):
            return await self.call(
                "sendAnimation",
                {
                    "chat_id": chat_id,
                    "animation": animation,
                    "caption": caption or None,
                    "parse_mode": "HTML" if caption else None,
                    "reply_markup": reply_markup,
                    "message_thread_id": message_thread_id,
                    "reply_parameters": (
                        {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
                        if reply_to_message_id
                        else None
                    ),
                },
            )
        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption
            data["parse_mode"] = "HTML"
        if width:
            data["width"] = str(width)
        if height:
            data["height"] = str(height)
        if message_thread_id:
            data["message_thread_id"] = str(message_thread_id)
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        if reply_to_message_id:
            data["reply_parameters"] = json.dumps({"message_id": reply_to_message_id, "allow_sending_without_reply": True})
        files = {"animation": (filename, animation, "video/mp4" if filename.endswith(".mp4") else "image/gif")}
        resp = await self._client.post(f"{self.base_url}/sendAnimation", data=data, files=files)
        try:
            return resp.json()
        except Exception:
            return {"ok": False, "error_code": resp.status_code, "description": resp.text[:300]}

    async def send_media_group_bytes(self, chat_id: int | str, photos: list[tuple[bytes, str]], caption: str = "") -> dict[str, Any]:
        if len(photos) == 1:
            return await self.send_photo_bytes(chat_id, photos[0][0], caption=caption, filename=photos[0][1])
        import json as _json

        media_list = []
        files = {}
        for idx, (blob, fname) in enumerate(photos[:10]):
            field = f"file_{idx}"
            is_vid = fname.endswith(".mp4")
            item: dict[str, Any] = {
                "type": "video" if is_vid else "photo",
                "media": f"attach://{field}",
            }
            if idx == 0 and caption:
                item["caption"] = caption
                item["parse_mode"] = "HTML"
            media_list.append(item)
            files[field] = (fname, blob, "video/mp4" if is_vid else "image/jpeg")

        data = {"chat_id": str(chat_id), "media": _json.dumps(media_list)}
        resp = await self._client.post(f"{self.base_url}/sendMediaGroup", data=data, files=files)
        return resp.json()

    async def download_file_by_id(self, file_id: str) -> tuple[bytes, str] | None:
        meta = await self.call("getFile", {"file_id": file_id})
        if not meta.get("ok"):
            return None
        file_path = meta["result"].get("file_path", "")
        if not file_path:
            return None
        r = await self._client.get(f"{self.file_url}/{file_path}")
        if r.status_code != 200:
            return None
        ct = "image/jpeg"
        if file_path.endswith(".png"):
            ct = "image/png"
        elif file_path.endswith(".webp"):
            ct = "image/webp"
        elif file_path.endswith(".mp4"):
            ct = "video/mp4"
        return r.content, ct
