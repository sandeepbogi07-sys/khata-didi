"""Meta WhatsApp Cloud API client for sending text replies and downloading voice media."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from app.config import is_missing_or_placeholder, load_dotenv


class WhatsAppConfigurationError(RuntimeError):
    """Raised when required WhatsApp Cloud API environment variables are missing."""


class WhatsAppAPIError(RuntimeError):
    """Raised when a Meta Graph API call fails."""


@dataclass(frozen=True)
class DownloadedMedia:
    """Raw audio bytes and MIME type fetched from Meta's temporary media URL."""

    data: bytes
    mime_type: str | None


class WhatsAppClient(Protocol):
    """Protocol for outbound WhatsApp replies and media downloads."""

    def send_text(self, to_phone: str, body: str) -> None: ...

    def download_media(self, media_id: str) -> DownloadedMedia: ...


class MetaWhatsAppClient:
    """Official Meta WhatsApp Cloud API client using httpx."""

    def __init__(
        self,
        *,
        access_token: str,
        phone_number_id: str,
        graph_api_version: str = "v25.0",
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if is_missing_or_placeholder(access_token):
            raise WhatsAppConfigurationError(
                "WHATSAPP_ACCESS_TOKEN is missing or still a placeholder."
            )
        if is_missing_or_placeholder(phone_number_id):
            raise WhatsAppConfigurationError(
                "WHATSAPP_PHONE_NUMBER_ID is missing or still a placeholder."
            )
        version = graph_api_version.strip().strip("/")
        if not version:
            raise WhatsAppConfigurationError("WHATSAPP_GRAPH_API_VERSION cannot be empty.")

        self.access_token = access_token.strip()
        self.phone_number_id = phone_number_id.strip()
        self.graph_api_version = version
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    @property
    def _graph_base(self) -> str:
        return f"https://graph.facebook.com/{self.graph_api_version}"

    @property
    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def send_text(self, to_phone: str, body: str) -> None:
        url = f"{self._graph_base}/{self.phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "text",
            "text": {"body": body},
        }
        try:
            if self._http_client is not None:
                response = self._http_client.post(
                    url,
                    json=payload,
                    headers=self._auth_headers,
                    timeout=self.timeout_seconds,
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    response = client.post(url, json=payload, headers=self._auth_headers)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # Never include recipient phone number or message body in the error string.
            raise WhatsAppAPIError(f"WhatsApp send_text failed ({type(exc).__name__}).") from exc

    def download_media(self, media_id: str) -> DownloadedMedia:
        cleaned_id = media_id.strip()
        if not cleaned_id:
            raise WhatsAppAPIError("Media ID is empty.")
        metadata_url = f"{self._graph_base}/{cleaned_id}"
        try:
            if self._http_client is not None:
                meta_resp = self._http_client.get(
                    metadata_url,
                    headers=self._auth_headers,
                    timeout=self.timeout_seconds,
                )
                meta_resp.raise_for_status()
                meta_json = meta_resp.json()
                media_url = meta_json.get("url")
                if not isinstance(media_url, str) or not media_url.strip():
                    raise WhatsAppAPIError("Media metadata missing download URL.")
                mime_type = meta_json.get("mime_type")
                file_resp = self._http_client.get(
                    media_url,
                    headers=self._auth_headers,
                    timeout=self.timeout_seconds,
                )
                file_resp.raise_for_status()
                return DownloadedMedia(
                    data=file_resp.content,
                    mime_type=mime_type if isinstance(mime_type, str) else None,
                )

            with httpx.Client(timeout=self.timeout_seconds) as client:
                meta_resp = client.get(metadata_url, headers=self._auth_headers)
                meta_resp.raise_for_status()
                meta_json = meta_resp.json()
                media_url = meta_json.get("url")
                if not isinstance(media_url, str) or not media_url.strip():
                    raise WhatsAppAPIError("Media metadata missing download URL.")
                mime_type = meta_json.get("mime_type")
                file_resp = client.get(media_url, headers=self._auth_headers)
                file_resp.raise_for_status()
                return DownloadedMedia(
                    data=file_resp.content,
                    mime_type=mime_type if isinstance(mime_type, str) else None,
                )
        except (httpx.HTTPError, ValueError) as exc:
            raise WhatsAppAPIError(
                f"WhatsApp download_media failed ({type(exc).__name__})."
            ) from exc


def create_whatsapp_client_from_env(env_path: Path | None = None) -> MetaWhatsAppClient:
    """Build a MetaWhatsAppClient from .env / environment variables."""
    load_dotenv(env_path)
    return MetaWhatsAppClient(
        access_token=os.environ.get("WHATSAPP_ACCESS_TOKEN", ""),
        phone_number_id=os.environ.get("WHATSAPP_PHONE_NUMBER_ID", ""),
        graph_api_version=os.environ.get("WHATSAPP_GRAPH_API_VERSION", "v25.0"),
    )
