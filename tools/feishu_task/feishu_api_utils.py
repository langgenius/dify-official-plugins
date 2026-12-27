"""
Feishu Open Platform client used by the Feishu tool plugins.

Every call goes straight to the official Open Platform (https://open.feishu.cn), with one of three
credentials (see FeishuRequest.for_tool):

- API Key (App ID / App Secret): as the app, with a tenant_access_token;
- OAuth: as the one person who authorized in the Dify console (OpenPlatformOAuth);
- Each user signs in: as whoever is chatting; each user signs in once through a link (UserSignIn).

Earlier versions sent the App ID / App Secret and every request to a
relay; that relay is no longer used.

Every Feishu and Lark tool plugin carries a copy of this module; only the constants below differ.
"""

import base64
import hashlib
import html
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from dify_plugin.entities.oauth import ToolOAuthCredentials
from dify_plugin.errors.tool import ToolProviderCredentialValidationError, ToolProviderOAuthError

# ── per-product constants (the Lark copy changes these) ───────────────
PRODUCT = "Feishu"
API_HOST = "https://open.feishu.cn"
ACCOUNTS_HOST = "https://accounts.feishu.cn"
WEBHOOK_HOSTS = ("open.feishu.cn",)
CALLBACK_PATH = "/feishu/callback"
# Times such as "2006-01-02 15:04:05" carry no zone; they are read in this one.
DEFAULT_TIMEZONE = "Asia/Shanghai"
# ──────────────────────────────────────────────────────────────────────

_TIMEOUT = 30
_token_cache: dict[tuple[str, str], tuple[str, float]] = {}
_token_lock = threading.Lock()


def auth(credentials):
    if credentials.get("auth_mode") == "per_user":
        _check_callback_url(credentials.get("redirect_uri"))
    if credentials.get("access_token"):
        try:
            FeishuRequest.from_credentials(credentials)._data("/open-apis/authen/v1/user_info", "get")
        except Exception as e:
            raise ToolProviderCredentialValidationError(f"Invalid or expired {PRODUCT} authorization: {e}")
        return
    app_id = credentials.get("app_id")
    app_secret = credentials.get("app_secret")
    if not app_id or not app_secret:
        raise ToolProviderCredentialValidationError("app_id and app_secret is required")
    try:
        assert FeishuRequest(app_id, app_secret).tenant_access_token is not None
    except Exception as e:
        raise ToolProviderCredentialValidationError(str(e))


def _json_param(value: Any, name: str, default: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        raise ValueError(f"{name}: the input string is not valid JSON ({e})") from e


def convert_add_records(json_str):
    """[{"field": value}, ...] -> [{"fields": {...}}, ...]"""
    data = _json_param(json_str, "records", None)
    if not isinstance(data, list):
        raise ValueError("records must be a JSON list")
    return [{"fields": item} for item in data]


def convert_update_records(json_str):
    """[{"record_id": ..., "fields": {...}}, ...], validated."""
    data = _json_param(json_str, "records", None)
    if not isinstance(data, list):
        raise ValueError("records must be a JSON list")
    if any(not isinstance(r, dict) or "fields" not in r or "record_id" not in r for r in data):
        raise ValueError("Each record must contain 'fields' and 'record_id'")
    return [{"record_id": r["record_id"], "fields": r["fields"]} for r in data]


def _seconds(value: Any, *, name: str = "time") -> Optional[int]:
    """Unix seconds from '2006-01-02 15:04:05' (DEFAULT_TIMEZONE), ISO 8601, or epoch seconds / ms."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        number = int(text)
        return number // 1000 if number > 10**11 else number
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(f"{name}: use the format 2006-01-02 15:04:05 (got '{text}')") from e
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(DEFAULT_TIMEZONE))
    return int(moment.timestamp())


def _today_bounds() -> tuple[int, int]:
    now = datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp()), int((start + timedelta(days=1) - timedelta(minutes=1)).timestamp())


def _split_contacts(value: str) -> tuple[list[str], list[str]]:
    emails, mobiles = [], []
    for item in re.split(r"[,，;\s]+", str(value or "")):
        item = item.strip()
        if item:
            (emails if "@" in item else mobiles).append(item)
    return emails, mobiles


def _strip_highlight(text: str) -> str:
    return re.sub(r"</?h[bl]?>|</?em>", "", str(text or ""))


def _column_name(index: int) -> str:
    """1 -> A, 27 -> AA"""
    name = ""
    while index > 0:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


class FeishuRequest:
    API_BASE_URL = API_HOST

    def __init__(self, app_id: str, app_secret: str, api_base_url: Optional[str] = None, user_access_token: Optional[str] = None):
        # api_base_url pointed at the old relay; it is accepted for compatibility and ignored.
        self.app_id = (app_id or "").strip()
        self.app_secret = (app_secret or "").strip()
        # Set for the OAuth credential: every call then acts as the person who authorized.
        self.user_access_token = (user_access_token or "").strip()

    @classmethod
    def from_credentials(cls, credentials: dict) -> "FeishuRequest":
        """The client for a credential: OAuth (the authorizing person) or App ID / App Secret (the app)."""
        return cls(credentials.get("app_id"), credentials.get("app_secret"), user_access_token=credentials.get("access_token"))

    @classmethod
    def for_tool(cls, tool) -> "FeishuRequest":
        """
        The client for the calling tool. With "Each user signs in" it acts as the chatting user; when that user
        has not signed in yet this raises SignInRequired, whose message is the sign-in link (see SignInAware).
        """
        credentials = tool.runtime.credentials
        if credentials.get("auth_mode") == "per_user" and not credentials.get("access_token"):
            sign_in = UserSignIn(credentials, tool.runtime.user_id, tool.session.storage)
            client = cls(credentials.get("app_id"), credentials.get("app_secret"), user_access_token=sign_in.access_token())
            client._sign_in = sign_in
            return client
        return cls.from_credentials(credentials)

    _sign_in: "Optional[UserSignIn]" = None

    # ── plumbing ──────────────────────────────────────────────────────

    @property
    def tenant_access_token(self) -> str:
        key = (self.app_id, self.app_secret)
        with _token_lock:
            cached = _token_cache.get(key)
            if cached and cached[1] > time.time() + 60:
                return cached[0]
        res = self.get_tenant_access_token(self.app_id, self.app_secret)
        token = res.get("tenant_access_token")
        if not token:
            raise Exception(res)
        with _token_lock:
            _token_cache[key] = (token, time.time() + int(res.get("expire", 7200)))
        return token

    def get_tenant_access_token(self, app_id: str, app_secret: str) -> dict:
        """https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal"""
        return self._send_request(
            "/open-apis/auth/v3/tenant_access_token/internal",
            require_token=False,
            payload={"app_id": app_id, "app_secret": app_secret},
        )

    def _send_request(
        self,
        path: str,
        method: str = "post",
        require_token: bool = True,
        payload: Optional[Any] = None,
        params: Optional[dict] = None,
        as_app: bool = False,
    ) -> dict:
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "Dify"}
        if require_token:
            token = self.tenant_access_token if as_app or not self.user_access_token else self.user_access_token
            headers["Authorization"] = f"Bearer {token}"
        clean = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        response = httpx.request(
            method=method.upper(),
            url=self.API_BASE_URL + path,
            headers=headers,
            params=clean,
            json=payload,
            timeout=_TIMEOUT,
        )
        try:
            res = response.json()
        except ValueError:
            raise Exception(f"{PRODUCT} API {path} answered HTTP {response.status_code}: {response.text[:300]}")
        if not isinstance(res, dict) or res.get("code") != 0:
            code = res.get("code") if isinstance(res, dict) else None
            if self._sign_in is not None and not as_app and (response.status_code == 401 or code in _USER_TOKEN_REJECTED):
                # The user's token was revoked, or the user left the organization: hand out a new sign-in link.
                raise SignInRequired(self._sign_in.expired())
            raise Exception(res)
        return res

    def _data(self, path: str, method: str = "post", **kwargs) -> dict:
        return self._send_request(path, method, **kwargs).get("data") or {}

    @staticmethod
    def _q(value: Any) -> str:
        return quote(str(value).strip(), safe="")

    # ── link / token resolution ───────────────────────────────────────

    def _wiki_object(self, wiki_token: str) -> tuple[str, str]:
        node = self._data("/open-apis/wiki/v2/spaces/get_node", "get", params={"token": wiki_token}).get("node") or {}
        return node.get("obj_token", ""), node.get("obj_type", "")

    def _token(self, value: Any, kinds: tuple[str, ...]) -> str:
        """A token, or a Feishu link to one (including /wiki/<node> links to that kind of object)."""
        text = str(value or "").strip()
        if not text.startswith(("http://", "https://")):
            return text
        parsed = urlparse(text)
        parts = [p for p in parsed.path.split("/") if p]
        for i, part in enumerate(parts[:-1]):
            if part in kinds:
                return parts[i + 1]
            if part == "wiki" and parts[i + 1] != "settings":
                obj_token, _ = self._wiki_object(parts[i + 1])
                if obj_token:
                    return obj_token
        raise ValueError(f"Could not find a {'/'.join(kinds)} token in {text}")

    def _doc_id(self, value: Any) -> str:
        return self._token(value, ("docx", "docs"))

    def _folder(self, value: Any) -> str:
        return self._token(value, ("folder",)) if value else ""

    def _app_token(self, value: Any) -> str:
        return self._token(value, ("base",))

    def _sheet_token(self, value: Any) -> str:
        return self._token(value, ("sheets",))

    @staticmethod
    def _task_guid(value: Any) -> str:
        text = str(value or "").strip()
        if text.startswith(("http://", "https://")):
            guid = (parse_qs(urlparse(text).query).get("guid") or [""])[0]
            if not guid:
                raise ValueError(f"Could not find a task guid in {text}")
            return guid
        return text

    @staticmethod
    def _space_id(value: Any) -> str:
        text = str(value or "").strip()
        if text.startswith(("http://", "https://")):
            parts = [p for p in urlparse(text).path.split("/") if p]
            return parts[-1]
        return text

    def _open_ids(self, phones_or_emails: str) -> list[str]:
        """
        open_ids for a comma-separated list of emails, mobile numbers or open_ids (ou_...).
        Emails and mobile numbers are looked up with the app's token (contact:user.id:readonly), which the
        OAuth credential does not have: there, pass open_ids.
        """
        emails, mobiles = _split_contacts(phones_or_emails)
        open_ids = [m for m in mobiles if m.startswith("ou_")]
        mobiles = [m for m in mobiles if not m.startswith("ou_")]
        if not emails and not mobiles:
            if not open_ids:
                raise ValueError("Give at least one email, mobile number or open_id (ou_...)")
            return open_ids
        if self.user_access_token and not (self.app_id and self.app_secret):
            raise ValueError(
                f"Looking people up by email or mobile number needs the App ID / App Secret credential; "
                f"with the OAuth credential, give their open_id (ou_...) instead"
            )
        data = self._send_request(
            "/open-apis/contact/v3/users/batch_get_id",
            params={"user_id_type": "open_id"},
            payload={"emails": emails, "mobiles": mobiles, "include_resigned": False},
            as_app=True,
        ).get("data") or {}
        found = [u["user_id"] for u in data.get("user_list") or [] if u.get("user_id")]
        missing = [u.get("email") or u.get("mobile") for u in data.get("user_list") or [] if not u.get("user_id")]
        if missing:
            raise ValueError(f"No {PRODUCT} user found for: {', '.join(m for m in missing if m)}")
        return open_ids + found

    # ── documents ─────────────────────────────────────────────────────

    def create_document(self, title: str, content: str, folder_token: str) -> dict:
        """Create a docx document, optionally with Markdown content. Returns title, url, type, token."""
        body: dict[str, Any] = {"title": title or ""}
        if folder_token:
            body["folder_token"] = self._folder(folder_token)
        document = self._data("/open-apis/docx/v1/documents", payload=body).get("document") or {}
        document_id = document.get("document_id", "")
        if content:
            self.write_document(document_id, content, "end")
        return {"title": document.get("title", title), "url": self._doc_url(document_id), "type": "docx", "token": document_id}

    def _doc_url(self, document_id: str) -> str:
        try:
            metas = self._data(
                "/open-apis/drive/v1/metas/batch_query",
                payload={"request_docs": [{"doc_token": document_id, "doc_type": "docx"}], "with_url": True},
            ).get("metas") or []
            return metas[0].get("url", "") if metas else ""
        except Exception:
            return ""

    def write_document(self, document_id: str, content: str, position: str = "end") -> dict:
        """
        Append (or prepend) Markdown to a document: the Markdown is converted to blocks by the Open Platform
        and inserted as one tree. [verify] docx/v1/documents/blocks/convert + .../descendant
        """
        document_id = self._doc_id(document_id)
        converted = self._data(
            "/open-apis/docx/v1/documents/blocks/convert", payload={"content_type": "markdown", "content": content or ""}
        )
        first = converted.get("first_level_block_ids") or []
        blocks = converted.get("blocks") or []
        if not first:
            return {"document_id": document_id, "inserted_blocks": 0}
        for block in blocks:
            # Merged table cells cannot be inserted; the converter may return read-only merge info.
            if isinstance(block.get("table"), dict):
                block["table"].get("property", {}).pop("merge_info", None)
        body: dict[str, Any] = {"children_id": first, "descendants": blocks}
        if position == "start":
            body["index"] = 0
        q = self._q(document_id)
        data = self._data(
            f"/open-apis/docx/v1/documents/{q}/blocks/{q}/descendant",
            params={"document_revision_id": -1},
            payload=body,
        )
        return {"document_id": document_id, "inserted_blocks": len(blocks), "document_revision_id": data.get("document_revision_id")}

    def get_document_content(self, document_id: str, mode: str = "markdown", lang: str = "0") -> str:
        document_id = self._doc_id(document_id)
        if mode == "text":
            data = self._data(
                f"/open-apis/docx/v1/documents/{self._q(document_id)}/raw_content", "get", params={"lang": lang or 0}
            )
            return data.get("content", "")
        return _blocks_to_markdown(self._all_blocks(document_id))

    def _all_blocks(self, document_id: str) -> list[dict]:
        blocks, page_token = [], ""
        while True:
            data = self.list_document_blocks(document_id, page_token, "open_id", 500)
            blocks.extend(data.get("items") or [])
            page_token = data.get("page_token") or ""
            if not data.get("has_more") or not page_token:
                return blocks

    def list_document_blocks(self, document_id: str, page_token: str, user_id_type: str = "open_id", page_size: int = 500) -> dict:
        document_id = self._doc_id(document_id)
        return self._data(
            f"/open-apis/docx/v1/documents/{self._q(document_id)}/blocks",
            "get",
            params={"page_size": page_size, "page_token": page_token, "user_id_type": user_id_type, "document_revision_id": -1},
        )

    # ── documents: find, inspect, edit, collaborate, convert ──────────

    def _authorization(self) -> dict:
        return {"Authorization": f"Bearer {self.user_access_token or self.tenant_access_token}", "User-Agent": "Dify"}

    def _raw(self, method: str, path: str, **kwargs) -> httpx.Response:
        """A request whose body is not JSON (file upload / download)."""
        response = httpx.request(method, self.API_BASE_URL + path, headers=self._authorization(), timeout=120, **kwargs)
        if response.status_code >= 400 or response.headers.get("content-type", "").startswith("application/json"):
            try:
                res = response.json()
            except ValueError:
                res = {"code": response.status_code, "msg": response.text[:300]}
            if response.status_code >= 400 or res.get("code") not in (0, None):
                raise Exception(res)
        return response

    def search_documents(self, query: str, doc_types: str = "", page_size: int = 20, page_token: str = "") -> dict:
        """Search cloud documents and wiki pages the caller can see."""
        types = [t.strip().upper() for t in str(doc_types or "").replace("，", ",").split(",") if t.strip()]
        doc_filter: dict[str, Any] = {"doc_types": types} if types else {}
        body = {"query": query or "", "doc_filter": doc_filter, "wiki_filter": dict(doc_filter), "page_size": max(1, min(int(page_size or 20), 20))}
        if page_token:
            body["page_token"] = page_token
        data = self._data("/open-apis/search/v2/doc_wiki/search", payload=body)
        items = []
        for unit in data.get("res_units") or []:
            meta = unit.get("result_meta") or {}
            items.append(
                {
                    "title": _strip_highlight(unit.get("title_highlighted", "")),
                    "summary": _strip_highlight(unit.get("summary_highlighted", "")),
                    "type": meta.get("doc_types") or unit.get("entity_type", ""),
                    "token": meta.get("token", ""),
                    "url": meta.get("url", ""),
                    "owner": meta.get("owner_name", ""),
                    "update_time": meta.get("update_time"),
                }
            )
        return {"items": items, "total": data.get("total"), "has_more": data.get("has_more", False), "page_token": data.get("page_token", "")}

    def list_folder(self, folder_token: str = "", page_size: int = 50, page_token: str = "") -> dict:
        """Files in a folder (or the root of the caller's space)."""
        return self._data(
            "/open-apis/drive/v1/files",
            "get",
            params={
                "folder_token": self._folder(folder_token) if folder_token else "",
                "page_size": max(1, min(int(page_size or 50), 200)),
                "page_token": page_token,
                "order_by": "EditedTime",
                "direction": "DESC",
            },
        )

    def get_document_info(self, document_id: str) -> dict:
        document_id = self._doc_id(document_id)
        document = self._data(f"/open-apis/docx/v1/documents/{self._q(document_id)}", "get").get("document") or {}
        info = {"document_id": document_id, "title": document.get("title", ""), "revision_id": document.get("revision_id")}
        try:
            metas = self._data(
                "/open-apis/drive/v1/metas/batch_query",
                payload={"request_docs": [{"doc_token": document_id, "doc_type": "docx"}], "with_url": True},
            ).get("metas") or []
            if metas:
                meta = metas[0]
                info.update(
                    url=meta.get("url", ""),
                    owner_id=meta.get("owner_id", ""),
                    create_time=meta.get("create_time"),
                    latest_modify_time=meta.get("latest_modify_time"),
                    latest_modify_user=meta.get("latest_modify_user", ""),
                )
        except Exception:
            pass
        return info

    def replace_text(self, document_id: str, find: str, replace: str, match_case: bool = True) -> dict:
        """
        Replace text everywhere in the document. Matches are made inside each styled text run, so a phrase that
        changes style midway (part bold, part plain) is not matched.
        """
        if not find:
            raise ValueError("find is required")
        document_id = self._doc_id(document_id)
        pattern = re.compile(re.escape(find), 0 if match_case else re.IGNORECASE)
        requests, count = [], 0
        for block in self._all_blocks(document_id):
            key = _TEXT_KEYS.get(block.get("block_type"))
            elements = ((block.get(key) or {}).get("elements") or []) if key else []
            changed = False
            for element in elements:
                run = element.get("text_run")
                if run and pattern.search(run.get("content", "")):
                    run["content"], n = pattern.subn(lambda _: replace or "", run["content"])
                    count += n
                    changed = True
            if changed:
                requests.append({"block_id": block["block_id"], "update_text_elements": {"elements": elements}})
        for i in range(0, len(requests), 200):
            self._data(
                f"/open-apis/docx/v1/documents/{self._q(document_id)}/blocks/batch_update",
                "patch",
                params={"document_revision_id": -1},
                payload={"requests": requests[i : i + 200]},
            )
        return {"document_id": document_id, "replacements": count, "blocks_changed": len(requests)}

    def _sections(self, document_id: str) -> tuple[list[dict], dict]:
        blocks = self._all_blocks(document_id)
        by_id = {b.get("block_id"): b for b in blocks}
        root = next((b for b in blocks if b.get("block_type") == 1), None) or {}
        return [by_id[c] for c in root.get("children") or [] if c in by_id], by_id

    @staticmethod
    def _heading_range(children: list[dict], heading: str) -> tuple[int, int]:
        """(index of the heading, index after its section) among the document's top-level blocks."""
        wanted = heading.strip().lstrip("#").strip().lower()
        for i, block in enumerate(children):
            kind = block.get("block_type")
            if kind in _HEADINGS and _inline((block.get(_HEADINGS[kind]) or {}).get("elements")).strip().lower() == wanted:
                end = i + 1
                while end < len(children) and not (children[end].get("block_type") in _HEADINGS and children[end]["block_type"] <= kind):
                    end += 1
                return i, end
        titles = [_inline((b.get(_HEADINGS[b["block_type"]]) or {}).get("elements")) for b in children if b.get("block_type") in _HEADINGS]
        raise ValueError(f"Heading '{heading}' not found. Headings: {', '.join(titles) or '(none)'}")

    def insert_content(self, document_id: str, content: str, heading: str, location: str = "section_end") -> dict:
        """Insert Markdown under a heading: right after it ("after_heading") or at the end of its section."""
        document_id = self._doc_id(document_id)
        children, _ = self._sections(document_id)
        start, end = self._heading_range(children, heading)
        index = start + 1 if location == "after_heading" else end
        converted = self._data("/open-apis/docx/v1/documents/blocks/convert", payload={"content_type": "markdown", "content": content or ""})
        first, blocks = converted.get("first_level_block_ids") or [], converted.get("blocks") or []
        if not first:
            return {"document_id": document_id, "inserted_blocks": 0}
        for block in blocks:
            if isinstance(block.get("table"), dict):
                block["table"].get("property", {}).pop("merge_info", None)
        q = self._q(document_id)
        self._data(
            f"/open-apis/docx/v1/documents/{q}/blocks/{q}/descendant",
            params={"document_revision_id": -1},
            payload={"children_id": first, "descendants": blocks, "index": index},
        )
        return {"document_id": document_id, "inserted_blocks": len(blocks), "index": index}

    def delete_content(self, document_id: str, heading: str = "", block_ids: str = "") -> dict:
        """Delete a heading with its whole section, or the given blocks (comma separated IDs)."""
        document_id = self._doc_id(document_id)
        q = self._q(document_id)
        if heading:
            children, _ = self._sections(document_id)
            start, end = self._heading_range(children, heading)
            self._send_request(
                f"/open-apis/docx/v1/documents/{q}/blocks/{q}/children/batch_delete",
                "delete",
                params={"document_revision_id": -1},
                payload={"start_index": start, "end_index": end},
            )
            return {"document_id": document_id, "deleted_blocks": end - start}
        ids = [i.strip() for i in str(block_ids or "").split(",") if i.strip()]
        if not ids:
            raise ValueError("Give a heading or block_ids")
        blocks = self._all_blocks(document_id)
        by_id = {b.get("block_id"): b for b in blocks}
        targets = []
        for block_id in ids:
            parent_id = (by_id.get(block_id) or {}).get("parent_id")
            siblings = (by_id.get(parent_id) or {}).get("children") or []
            if block_id not in siblings:
                raise ValueError(f"Block {block_id} not found in the document")
            targets.append((parent_id, siblings.index(block_id)))
        for parent_id, index in sorted(targets, key=lambda t: (t[0], -t[1])):
            self._send_request(
                f"/open-apis/docx/v1/documents/{q}/blocks/{self._q(parent_id)}/children/batch_delete",
                "delete",
                params={"document_revision_id": -1},
                payload={"start_index": index, "end_index": index + 1},
            )
        return {"document_id": document_id, "deleted_blocks": len(targets)}

    def list_comments(self, document_id: str, is_solved: Optional[bool] = None, page_size: int = 50, page_token: str = "") -> dict:
        document_id = self._doc_id(document_id)
        params: dict[str, Any] = {"file_type": "docx", "page_size": page_size, "page_token": page_token, "user_id_type": "open_id"}
        if is_solved is not None:
            params["is_solved"] = "true" if is_solved else "false"
        data = self._data(f"/open-apis/drive/v1/files/{self._q(document_id)}/comments", "get", params=params)
        comments = []
        for item in data.get("items") or []:
            replies = (item.get("reply_list") or {}).get("replies") or []
            comments.append(
                {
                    "comment_id": item.get("comment_id"),
                    "quote": item.get("quote", ""),
                    "is_solved": item.get("is_solved", False),
                    "create_time": item.get("create_time"),
                    "replies": [
                        {
                            "user_id": r.get("user_id"),
                            "text": "".join(((e.get("text_run") or {}).get("text") or "") for e in (r.get("content") or {}).get("elements") or []),
                            "create_time": r.get("create_time"),
                        }
                        for r in replies
                    ],
                }
            )
        return {"comments": comments, "has_more": data.get("has_more", False), "page_token": data.get("page_token", "")}

    def add_comment(self, document_id: str, content: str) -> dict:
        """A comment on the whole document."""
        if not (content or "").strip():
            raise ValueError("content is required")
        document_id = self._doc_id(document_id)
        body = {"reply_list": {"replies": [{"content": {"elements": [{"type": "text_run", "text_run": {"text": content}}]}}]}}
        return self._data(f"/open-apis/drive/v1/files/{self._q(document_id)}/comments", params={"file_type": "docx"}, payload=body)

    def share_document(self, document_id: str, member: str, perm: str = "view", need_notification: bool = True) -> dict:
        """Give a person (email / open_id) or a group chat (oc_...) access: view, edit or full_access."""
        member = (member or "").strip()
        if not member:
            raise ValueError("member is required")
        if perm not in ("view", "edit", "full_access"):
            raise ValueError("perm must be view, edit or full_access")
        if member.startswith("oc_"):
            member_type, kind = "openchat", "chat"
        elif member.startswith("ou_"):
            member_type, kind = "openid", "user"
        elif "@" in member:
            member_type, kind = "email", "user"
        else:
            raise ValueError("member must be an email, an open_id (ou_...) or a group chat ID (oc_...)")
        document_id = self._doc_id(document_id)
        return self._data(
            f"/open-apis/drive/v1/permissions/{self._q(document_id)}/members",
            params={"type": "docx", "need_notification": "true" if need_notification else "false"},
            payload={"member_type": member_type, "member_id": member, "perm": perm, "type": kind},
        )

    def _wait(self, path: str, params: dict, what: str) -> dict:
        for _ in range(40):
            result = self._data(path, "get", params=params).get("result") or {}
            status = result.get("job_status")
            if status == 0:
                return result
            if status not in (1, 2, None):
                raise Exception(f"{what} failed: {result.get('job_error_msg') or status}")
            time.sleep(1.5)
        raise Exception(f"{what} did not finish within a minute")

    def export_document(self, document_id: str, file_extension: str = "docx") -> tuple[bytes, str, str]:
        """Export to docx or pdf. Returns (content, file name, mime type)."""
        if file_extension not in ("docx", "pdf"):
            raise ValueError("file_extension must be docx or pdf")
        document_id = self._doc_id(document_id)
        ticket = self._data("/open-apis/drive/v1/export_tasks", payload={"file_extension": file_extension, "token": document_id, "type": "docx"}).get("ticket")
        result = self._wait(f"/open-apis/drive/v1/export_tasks/{self._q(ticket)}", {"token": document_id}, "Export")
        content = self._raw("GET", f"/open-apis/drive/v1/export_tasks/file/{self._q(result['file_token'])}/download").content
        name = (result.get("file_name") or document_id) + f".{file_extension}"
        mime = "application/pdf" if file_extension == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return content, name, mime

    def import_document(self, content: bytes, file_name: str, folder_token: str = "", title: str = "") -> dict:
        """Turn a docx / doc / md / txt / html file into a new document."""
        extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        if extension == "markdown":
            extension = "md"
        if extension not in ("docx", "doc", "md", "txt", "html"):
            raise ValueError("Only .docx, .doc, .md, .txt and .html files can be imported")
        extra = json.dumps({"obj_type": "docx", "file_extension": extension})
        upload = self._raw(
            "POST",
            "/open-apis/drive/v1/medias/upload_all",
            data={"file_name": file_name, "parent_type": "ccm_import_open", "parent_node": "", "size": str(len(content)), "extra": extra},
            files={"file": (file_name, content)},
        ).json()
        file_token = (upload.get("data") or {}).get("file_token")
        if not file_token:
            raise Exception(upload)
        body = {
            "file_extension": extension,
            "file_token": file_token,
            "type": "docx",
            "file_name": title or file_name.rsplit(".", 1)[0],
            "point": {"mount_type": 1, "mount_key": self._folder(folder_token) if folder_token else ""},
        }
        ticket = self._data("/open-apis/drive/v1/import_tasks", payload=body).get("ticket")
        result = self._wait(f"/open-apis/drive/v1/import_tasks/{self._q(ticket)}", {}, "Import")
        return {"document_id": result.get("token", ""), "url": result.get("url", ""), "title": body["file_name"]}

    # ── messages ──────────────────────────────────────────────────────

    @staticmethod
    def _clean_content(content: str) -> str:
        return str(content or "").strip('"').replace(r"\"", '"').replace(r"\\", "\\")

    def send_bot_message(self, receive_id_type: str, receive_id: str, msg_type: str, content: str) -> dict:
        return self._data(
            "/open-apis/im/v1/messages",
            params={"receive_id_type": receive_id_type},
            payload={"receive_id": receive_id, "msg_type": msg_type, "content": self._clean_content(content)},
        )

    def send_webhook_message(self, webhook: str, msg_type: str, content: str) -> dict:
        """Post to a custom-bot webhook (only official bot webhook URLs are accepted)."""
        parsed = urlparse(str(webhook or "").strip())
        if parsed.scheme != "https" or parsed.hostname not in WEBHOOK_HOSTS or not parsed.path.startswith("/open-apis/bot/"):
            raise ValueError(f"webhook must be a {PRODUCT} custom bot URL: https://{WEBHOOK_HOSTS[0]}/open-apis/bot/v2/hook/...")
        body_content = _json_param(self._clean_content(content), "content", {})
        body = {"msg_type": msg_type, ("card" if msg_type == "interactive" else "content"): body_content}
        response = httpx.post(parsed.geturl(), json=body, timeout=_TIMEOUT)
        try:
            res = response.json()
        except ValueError:
            raise Exception(f"Webhook answered HTTP {response.status_code}: {response.text[:300]}")
        if res.get("code", res.get("StatusCode", 0)) != 0:
            raise Exception(res)
        return res

    def get_chat_messages(self, container_id: str, start_time: str, end_time: str, page_token: str, sort_type: str = "ByCreateTimeAsc", page_size: int = 20) -> dict:
        return self._data(
            "/open-apis/im/v1/messages",
            "get",
            params={
                "container_id_type": "chat",
                "container_id": container_id,
                "start_time": _seconds(start_time, name="start_time"),
                "end_time": _seconds(end_time, name="end_time"),
                "sort_type": sort_type,
                "page_token": page_token,
                "page_size": page_size,
            },
        )

    def get_thread_messages(self, container_id: str, page_token: str, sort_type: str = "ByCreateTimeAsc", page_size: int = 20) -> dict:
        return self._data(
            "/open-apis/im/v1/messages",
            "get",
            params={"container_id_type": "thread", "container_id": container_id, "sort_type": sort_type, "page_token": page_token, "page_size": page_size},
        )

    # ── tasks (task v2) ───────────────────────────────────────────────

    @staticmethod
    def _task_time(value: Any, name: str) -> Optional[dict]:
        seconds = _seconds(value, name=name)
        return None if seconds is None else {"timestamp": str(seconds * 1000), "is_all_day": False}

    def _task_body(self, summary, start_time, end_time, completed_time, description) -> dict:
        task: dict[str, Any] = {}
        if summary:
            task["summary"] = summary
        if description:
            task["description"] = description
        if (start := self._task_time(start_time, "start_time")) is not None:
            task["start"] = start
        if (due := self._task_time(end_time, "end_time")) is not None:
            task["due"] = due
        if (done := _seconds(completed_time, name="completed_time")) is not None:
            task["completed_at"] = str(done * 1000)
        return task

    def create_task(
        self, summary: str, start_time: str, end_time: str, completed_time: str, description: str,
        *, tasklist: Optional[dict[str, str]] = None,
    ) -> dict:
        task = self._task_body(summary, start_time, end_time, completed_time, description)
        if tasklist:
            task["tasklists"] = [tasklist]
        return self._data("/open-apis/task/v2/tasks", payload=task)

    def update_task(self, task_guid: str, summary: str, start_time: str, end_time: str, completed_time: str, description: str) -> dict:
        task = self._task_body(summary, start_time, end_time, completed_time, description)
        if not task:
            raise ValueError("Nothing to update")
        return self._data(
            f"/open-apis/task/v2/tasks/{self._q(self._task_guid(task_guid))}",
            "patch",
            payload={"task": task, "update_fields": list(task)},
        )

    def delete_task(self, task_guid: str) -> dict:
        return self._send_request(f"/open-apis/task/v2/tasks/{self._q(self._task_guid(task_guid))}", "delete")

    def add_members(self, task_guid: str, member_phone_or_email: str, member_role: str) -> dict:
        members = [{"id": open_id, "type": "user", "role": member_role or "assignee"} for open_id in self._open_ids(member_phone_or_email)]
        return self._send_request(
            f"/open-apis/task/v2/tasks/{self._q(self._task_guid(task_guid))}/add_members",
            params={"user_id_type": "open_id"},
            payload={"members": members},
        )

    # ── wiki ──────────────────────────────────────────────────────────

    def get_wiki_nodes(self, space_id: str, parent_node_token: str, page_token: str, page_size: int = 20) -> dict:
        return self._data(
            f"/open-apis/wiki/v2/spaces/{self._q(self._space_id(space_id))}/nodes",
            "get",
            params={"parent_node_token": parent_node_token, "page_token": page_token, "page_size": page_size},
        )

    # ── calendar (the app's own primary calendar) ─────────────────────

    def get_primary_calendar(self, user_id_type: str = "open_id") -> dict:
        return self._data("/open-apis/calendar/v4/calendars/primary", params={"user_id_type": user_id_type})

    def _calendar_id(self) -> str:
        calendars = self.get_primary_calendar().get("calendars") or []
        calendar_id = ((calendars[0] if calendars else {}).get("calendar") or {}).get("calendar_id")
        if not calendar_id:
            raise Exception("The app has no primary calendar")
        return calendar_id

    @staticmethod
    def _event_time(value: Any, name: str) -> Optional[dict]:
        seconds = _seconds(value, name=name)
        return None if seconds is None else {"timestamp": str(seconds), "timezone": DEFAULT_TIMEZONE}

    def create_event(self, summary: str, description: str, start_time: str, end_time: str, attendee_ability: str, need_notification: bool = True, auto_record: bool = False) -> dict:
        body: dict[str, Any] = {
            "summary": summary or "",
            "description": description or "",
            "need_notification": bool(need_notification),
            "start_time": self._event_time(start_time, "start_time"),
            "end_time": self._event_time(end_time, "end_time"),
            "attendee_ability": attendee_ability or "none",
        }
        if auto_record:
            body["vchat"] = {"vc_type": "vc", "meeting_settings": {"auto_record": True}}
        return self._data(f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events", payload=body)

    def update_event(self, event_id: str, summary: str, description: str, need_notification: bool, start_time: str, end_time: str, auto_record: bool) -> dict:
        body: dict[str, Any] = {}
        if summary:
            body["summary"] = summary
        if description:
            body["description"] = description
        if start_time:
            body["start_time"] = self._event_time(start_time, "start_time")
        if end_time:
            body["end_time"] = self._event_time(end_time, "end_time")
        if need_notification is not None:
            body["need_notification"] = bool(need_notification)
        if auto_record:
            body["vchat"] = {"vc_type": "vc", "meeting_settings": {"auto_record": bool(auto_record)}}
        return self._data(f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events/{self._q(event_id)}", "patch", payload=body)

    def delete_event(self, event_id: str, need_notification: bool = True) -> dict:
        return self._send_request(
            f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events/{self._q(event_id)}",
            "delete",
            params={"need_notification": "true" if need_notification else "false"},
        )

    def list_events(self, start_time: str, end_time: str, page_token: str, page_size: int = 50) -> dict:
        today_start, today_end = _today_bounds()
        return self._data(
            f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events",
            "get",
            params={
                "start_time": _seconds(start_time, name="start_time") or today_start,
                "end_time": _seconds(end_time, name="end_time") or today_end,
                "page_token": page_token,
                "page_size": max(50, min(int(page_size or 50), 1000)),
            },
        )

    def search_events(self, query: str, start_time: str, end_time: str, page_token: str, user_id_type: str = "open_id", page_size: int = 20) -> dict:
        today_start, today_end = _today_bounds()
        body = {
            "query": query,
            "filter": {
                "start_time": {"timestamp": str(_seconds(start_time, name="start_time") or today_start)},
                "end_time": {"timestamp": str(_seconds(end_time, name="end_time") or today_end)},
            },
        }
        return self._data(
            f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events/search",
            params={"user_id_type": user_id_type, "page_token": page_token, "page_size": page_size},
            payload=body,
        )

    def add_event_attendees(self, event_id: str, attendee_phone_or_email: str, need_notification: bool = True) -> dict:
        attendees = [{"type": "user", "user_id": open_id} for open_id in self._open_ids(attendee_phone_or_email)]
        return self._data(
            f"/open-apis/calendar/v4/calendars/{self._q(self._calendar_id())}/events/{self._q(event_id)}/attendees",
            params={"user_id_type": "open_id"},
            payload={"attendees": attendees, "need_notification": bool(need_notification)},
        )

    # ── spreadsheets ──────────────────────────────────────────────────

    def create_spreadsheet(self, title: str, folder_token: str) -> dict:
        body: dict[str, Any] = {"title": title or ""}
        if folder_token:
            body["folder_token"] = self._folder(folder_token)
        return self._data("/open-apis/sheets/v3/spreadsheets", payload=body)

    def get_spreadsheet(self, spreadsheet_token: str, user_id_type: str = "open_id") -> dict:
        return self._data(f"/open-apis/sheets/v3/spreadsheets/{self._q(self._sheet_token(spreadsheet_token))}", "get", params={"user_id_type": user_id_type})

    def list_spreadsheet_sheets(self, spreadsheet_token: str) -> dict:
        return self._data(f"/open-apis/sheets/v3/spreadsheets/{self._q(self._sheet_token(spreadsheet_token))}/sheets/query", "get")

    def _sheet(self, token: str, sheet_id: str, sheet_name: str) -> dict:
        sheets = self.list_spreadsheet_sheets(token).get("sheets") or []
        for sheet in sheets:
            if (sheet_id and sheet.get("sheet_id") == sheet_id) or (not sheet_id and sheet_name and sheet.get("title") == sheet_name):
                return sheet
        if not sheet_id and not sheet_name and sheets:
            return sheets[0]
        raise ValueError(f"Sheet '{sheet_id or sheet_name}' not found; sheets: {', '.join(s.get('title', '') for s in sheets)}")

    def _add_dimension(self, token, sheet_id, sheet_name, length, values, dimension: str) -> dict:
        token = self._sheet_token(token)
        sheet = self._sheet(token, sheet_id, sheet_name)
        grid = sheet.get("grid_properties") or {}
        rows, cols = int(grid.get("row_count") or 0), int(grid.get("column_count") or 0)
        q = self._q(token)
        result = self._data(
            f"/open-apis/sheets/v2/spreadsheets/{q}/dimension_range",
            payload={"dimension": {"sheetId": sheet["sheet_id"], "majorDimension": dimension, "length": int(length)}},
        )
        table = _json_param(values, "values", [])
        if table:
            if not isinstance(table, list) or not all(isinstance(r, list) for r in table):
                raise ValueError('values must be a list of rows, e.g. [["a","b"],[1,2]]')
            width = max(len(r) for r in table)
            if dimension == "ROWS":
                cell_range = f"{sheet['sheet_id']}!A{rows + 1}:{_column_name(width)}{rows + len(table)}"
            else:
                cell_range = f"{sheet['sheet_id']}!{_column_name(cols + 1)}1:{_column_name(cols + width)}{len(table)}"
            result["values"] = self._data(f"/open-apis/sheets/v2/spreadsheets/{q}/values", "put", payload={"valueRange": {"range": cell_range, "values": table}})
        return result

    def add_rows(self, spreadsheet_token: str, sheet_id: str, sheet_name: str, length: int, values: str) -> dict:
        return self._add_dimension(spreadsheet_token, sheet_id, sheet_name, length, values, "ROWS")

    def add_cols(self, spreadsheet_token: str, sheet_id: str, sheet_name: str, length: int, values: str) -> dict:
        return self._add_dimension(spreadsheet_token, sheet_id, sheet_name, length, values, "COLUMNS")

    def _read_range(self, token: str, cell_range: str, user_id_type: str) -> dict:
        return self._data(
            f"/open-apis/sheets/v2/spreadsheets/{self._q(token)}/values/{quote(cell_range, safe='!:')}",
            "get",
            params={"valueRenderOption": "ToString", "dateTimeRenderOption": "FormattedString", "user_id_type": user_id_type},
        )

    def read_rows(self, spreadsheet_token: str, sheet_id: str, sheet_name: str, start_row: int, num_rows: int, user_id_type: str = "open_id") -> dict:
        token = self._sheet_token(spreadsheet_token)
        sheet = self._sheet(token, sheet_id, sheet_name)
        cols = int((sheet.get("grid_properties") or {}).get("column_count") or 1)
        start = max(int(start_row or 1), 1)
        end = start + max(int(num_rows or 1), 1) - 1
        return self._read_range(token, f"{sheet['sheet_id']}!A{start}:{_column_name(cols)}{end}", user_id_type)

    def read_cols(self, spreadsheet_token: str, sheet_id: str, sheet_name: str, start_col: int, num_cols: int, user_id_type: str = "open_id") -> dict:
        token = self._sheet_token(spreadsheet_token)
        sheet = self._sheet(token, sheet_id, sheet_name)
        rows = int((sheet.get("grid_properties") or {}).get("row_count") or 1)
        start = max(int(start_col or 1), 1)
        end = start + max(int(num_cols or 1), 1) - 1
        return self._read_range(token, f"{sheet['sheet_id']}!{_column_name(start)}1:{_column_name(end)}{rows}", user_id_type)

    def read_table(self, spreadsheet_token: str, sheet_id: str, sheet_name: str, num_range: str, query: str, user_id_type: str = "open_id") -> dict:
        token = self._sheet_token(spreadsheet_token)
        sheet = self._sheet(token, sheet_id, sheet_name)
        if (query or "").strip().lower() == "all" or not (num_range or "").strip():
            grid = sheet.get("grid_properties") or {}
            cols = min(int(grid.get("column_count") or 1), 100)
            cell_range = f"{sheet['sheet_id']}!A1:{_column_name(cols)}{int(grid.get('row_count') or 1)}"
        else:
            cell_range = f"{sheet['sheet_id']}!{num_range.strip().split('!')[-1]}"
        return self._read_range(token, cell_range, user_id_type)

    # ── Base (bitable) ────────────────────────────────────────────────

    def create_base(self, name: str, folder_token: str) -> dict:
        body: dict[str, Any] = {"name": name or ""}
        if folder_token:
            body["folder_token"] = self._folder(folder_token)
        return self._data("/open-apis/bitable/v1/apps", payload=body)

    def _tables(self, app_token: str) -> list[dict]:
        tables, page_token = [], ""
        while True:
            data = self._data(f"/open-apis/bitable/v1/apps/{self._q(app_token)}/tables", "get", params={"page_size": 100, "page_token": page_token})
            tables.extend(data.get("items") or [])
            page_token = data.get("page_token") or ""
            if not data.get("has_more") or not page_token:
                return tables

    def _table_id(self, app_token: str, table_id: str, table_name: str) -> str:
        if table_id:
            return table_id
        if not table_name:
            raise ValueError("Give table_id or table_name")
        for table in self._tables(app_token):
            if table.get("name") == table_name:
                return table["table_id"]
        raise ValueError(f"Table '{table_name}' not found")

    def _records_path(self, app_token: str, table_id: str, table_name: str) -> str:
        app_token = self._app_token(app_token)
        return f"/open-apis/bitable/v1/apps/{self._q(app_token)}/tables/{self._q(self._table_id(app_token, table_id, table_name))}/records"

    def add_records(self, app_token: str, table_id: str, table_name: str, records: str, user_id_type: str = "open_id") -> dict:
        return self._data(f"{self._records_path(app_token, table_id, table_name)}/batch_create", params={"user_id_type": user_id_type}, payload={"records": convert_add_records(records)})

    def update_records(self, app_token: str, table_id: str, table_name: str, records: str, user_id_type: str) -> dict:
        return self._data(f"{self._records_path(app_token, table_id, table_name)}/batch_update", params={"user_id_type": user_id_type}, payload={"records": convert_update_records(records)})

    def delete_records(self, app_token: str, table_id: str, table_name: str, record_ids: str) -> dict:
        return self._data(f"{self._records_path(app_token, table_id, table_name)}/batch_delete", payload={"records": _json_param(record_ids, "record_ids", [])})

    def search_record(self, app_token: str, table_id: str, table_name: str, view_id: str, field_names: str, sort: str, filters: str, page_token: str, automatic_fields: bool = False, user_id_type: str = "open_id", page_size: int = 20) -> dict:
        body: dict[str, Any] = {}
        if view_id:
            body["view_id"] = view_id
        if field_names:
            body["field_names"] = _json_param(field_names, "field_names", [])
        if sort:
            body["sort"] = _json_param(sort, "sort", [])
        if filters:
            body["filter"] = _json_param(filters, "filter", {})
        if automatic_fields:
            body["automatic_fields"] = True
        return self._data(f"{self._records_path(app_token, table_id, table_name)}/search", params={"user_id_type": user_id_type, "page_token": page_token, "page_size": page_size}, payload=body)

    def get_base_info(self, app_token: str) -> dict:
        return self._data(f"/open-apis/bitable/v1/apps/{self._q(self._app_token(app_token))}", "get")

    def create_table(self, app_token: str, table_name: str, default_view_name: str, fields: str) -> dict:
        table: dict[str, Any] = {"name": table_name, "fields": _json_param(fields, "fields", [])}
        if default_view_name:
            table["default_view_name"] = default_view_name
        return self._data(f"/open-apis/bitable/v1/apps/{self._q(self._app_token(app_token))}/tables", payload={"table": table})

    def delete_tables(self, app_token: str, table_ids: str, table_names: str) -> dict:
        app_token = self._app_token(app_token)
        ids = list(_json_param(table_ids, "table_ids", []))
        names = _json_param(table_names, "table_names", [])
        if names:
            by_name = {t.get("name"): t.get("table_id") for t in self._tables(app_token)}
            unknown = [n for n in names if n not in by_name]
            if unknown:
                raise ValueError(f"Tables not found: {', '.join(unknown)}")
            ids += [by_name[n] for n in names]
        if not ids:
            raise ValueError("Give table_ids or table_names")
        self._send_request(f"/open-apis/bitable/v1/apps/{self._q(app_token)}/tables/batch_delete", payload={"table_ids": ids})
        return {"deleted_table_ids": ids}

    def list_tables(self, app_token: str, page_token: str, page_size: int = 20) -> dict:
        return self._data(f"/open-apis/bitable/v1/apps/{self._q(self._app_token(app_token))}/tables", "get", params={"page_token": page_token, "page_size": page_size})

    def read_records(self, app_token: str, table_id: str, table_name: str, record_ids: str, user_id_type: str = "open_id") -> dict:
        return self._data(f"{self._records_path(app_token, table_id, table_name)}/batch_get", payload={"record_ids": _json_param(record_ids, "record_ids", []), "user_id_type": user_id_type})


# ── OAuth (the Dify "OAuth" credential: act as the person who authorized) ──


class OpenPlatformOAuth:
    """
    Mixin for the plugin's ToolProvider: ``class XProvider(OpenPlatformOAuth, ToolProvider)``.
    Deliberately not a ToolProvider itself: the plugin runtime loads exactly one ToolProvider subclass per file.

    Subclasses set OAUTH_SCOPES (user token scopes, space separated). The OAuth client's App ID / App Secret
    are those of a custom app whose Redirect URLs include Dify's callback URL for this plugin.
    """

    OAUTH_SCOPES = ""

    def _oauth_scope(self, system_credentials) -> str:
        items = (system_credentials.get("scope") or self.OAUTH_SCOPES).replace(",", " ").split()
        return " ".join(dict.fromkeys(["offline_access", *items]))

    def _oauth_get_authorization_url(self, redirect_uri: str, system_credentials) -> str:
        params = {
            "client_id": system_credentials["client_id"],
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": self._oauth_scope(system_credentials),
            "state": secrets.token_urlsafe(16),
            "prompt": "consent",
        }
        return f"{ACCOUNTS_HOST}/open-apis/authen/v1/authorize?{urlencode(params)}"

    def _oauth_get_credentials(self, redirect_uri: str, system_credentials, request) -> ToolOAuthCredentials:
        if request.args.get("error"):
            raise ToolProviderOAuthError(f"{PRODUCT} authorization failed: {request.args.get('error')}")
        code = request.args.get("code")
        if not code:
            raise ToolProviderOAuthError(f"{PRODUCT} did not return an authorization code")
        return _oauth_token(
            {
                "grant_type": "authorization_code",
                "client_id": system_credentials["client_id"],
                "client_secret": system_credentials["client_secret"],
                "code": code,
                "redirect_uri": redirect_uri,
            }
        )

    def _oauth_refresh_credentials(self, redirect_uri: str, system_credentials, credentials) -> ToolOAuthCredentials:
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            raise ToolProviderOAuthError("No refresh token: enable the offline_access scope for the app and authorize again")
        return _oauth_token(
            {
                "grant_type": "refresh_token",
                "client_id": system_credentials["client_id"],
                "client_secret": system_credentials["client_secret"],
                "refresh_token": refresh_token,
            },
            refresh_token,
        )


def _oauth_token(body: dict, previous_refresh_token: str = "") -> ToolOAuthCredentials:
    """POST /open-apis/authen/v2/oauth/token; the refresh token is single-use, so the newest one is kept."""
    try:
        response = httpx.post(f"{API_HOST}/open-apis/authen/v2/oauth/token", json=body, timeout=_TIMEOUT)
        payload = response.json()
    except (httpx.HTTPError, ValueError) as e:
        raise ToolProviderOAuthError(f"Could not reach {PRODUCT}: {e}") from e
    if response.status_code != 200 or payload.get("code", 0) != 0 or not payload.get("access_token"):
        detail = payload.get("error_description") or payload.get("msg") or payload.get("error") or response.text[:300]
        raise ToolProviderOAuthError(f"{PRODUCT} authorization failed: {detail}")
    expires_in = int(payload.get("expires_in", 7200))
    return ToolOAuthCredentials(
        credentials={"access_token": payload["access_token"], "refresh_token": payload.get("refresh_token") or previous_refresh_token},
        expires_at=int(time.time()) + max(expires_in - 120, 0),
    )


# ── "Each user signs in": every chat user acts as themselves ─────────
#
# The credential holds the app (App ID, App Secret) and the URL of this plugin's sign-in callback endpoint.
# A user's token is obtained the first time a tool needs it:
# 1. no token for runtime.user_id: save a pending sign-in (random state + PKCE verifier) and reply with a
#    short sign-in link (SignInAware turns SignInRequired into that reply);
# 2. the platform redirects the browser to the callback endpoint, which only stores the authorization code
#    under its state (it holds no secret and cannot redeem it);
# 3. on the user's next request the tool redeems the code with the App Secret and the verifier and keeps
#    the token in plugin storage, encrypted with a key derived from the App Secret (rotating the secret signs
#    everyone out). Refresh tokens are single-use: the newest one is always kept.

# User token errors meaning "this token is no longer valid".
_USER_TOKEN_REJECTED = {99991661, 99991663, 99991668, 99991677}
_PENDING_TTL = 15 * 60  # a sign-in link stays usable this long; authorization codes live about 5 minutes
_EXPIRY_MARGIN = 120  # refresh an access token this many seconds before it expires
_STATE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
# The agent gets a short link (?start=<id>) that redirects to the sign-in page: agents retype links,
# and a long random state does not always survive that. Lowercase without look-alikes.
_START_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
_START_LENGTH = 12
_EXPIRED_INTRO = (
    "The user signed in, but came back to the chat after the sign-in had expired (it has to be finished within "
    "about 5 minutes). Give them this exact link to sign in again (valid for 15 minutes), ask them to reply as soon "
    "as they have signed in, and call this tool again after they say they are done:\n"
)


class SignInRequired(Exception):
    """The calling user has to (finish) signing in; the message is what to tell them, ending with the link."""


class UserAuthError(Exception):
    """Per-user sign-in is misconfigured, or the platform rejected it."""

    def __init__(self, message: str, status: Optional[int] = None, error: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.error = error


class SignInAware:
    """
    Mixin for the plugin's tools: ``class XTool(SignInAware, Tool)``. When the chatting user has not signed in
    yet, the tool answers with the sign-in link instead of failing. Deliberately not a Tool itself: the plugin
    runtime loads exactly one Tool subclass per file.
    """

    def invoke(self, tool_parameters: dict):
        try:
            yield from super().invoke(tool_parameters)
        except (SignInRequired, UserAuthError) as e:
            yield self.create_text_message(str(e))


def _check_callback_url(value: Any) -> None:
    parsed = urlparse(str(value or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ToolProviderCredentialValidationError(
            f"Each user signs in needs the Sign-in Callback URL: create this plugin's '{PRODUCT} sign-in' endpoint "
            f"and paste its {CALLBACK_PATH} URL."
        )
    if (parsed.hostname or "").lower() in ("localhost", "127.0.0.1", "::1"):
        raise ToolProviderCredentialValidationError(
            "The Sign-in Callback URL points to localhost, which users' browsers cannot reach; use your Dify domain."
        )
    if not parsed.path.endswith(CALLBACK_PATH):
        raise ToolProviderCredentialValidationError(f"The Sign-in Callback URL should end in {CALLBACK_PATH}.")


def _signin_key(state: str) -> str:
    return f"signin/{state}"


def _code_key(state: str) -> str:
    return f"signin/{state}.code"


def _start_key(start: str) -> str:
    return f"signin/go/{start}"


def _valid_state(state: str) -> bool:
    return 20 <= len(state) <= 64 and set(state) <= _STATE_CHARS


def _valid_start(start: str) -> bool:
    return len(start) == _START_LENGTH and set(start) <= set(_START_ALPHABET)


class _UserTokenStore:
    """Per-user records in plugin storage, encrypted with a key derived from the App Secret."""

    def __init__(self, storage: Any, credentials: dict, user_id: str):
        self._storage = storage
        digest = hashlib.sha256(f"{credentials.get('app_id', '')}|{user_id}".encode()).hexdigest()
        self._prefix = f"user/{digest}/"
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=f"dify-{PRODUCT.lower()}-per-user-token".encode()).derive(
            (credentials.get("app_secret") or "").encode()
        )
        self._fernet = Fernet(base64.urlsafe_b64encode(key))

    def load(self, name: str) -> Optional[dict]:
        key = self._prefix + name
        if not self._storage.exist(key):
            return None
        try:
            return json.loads(self._fernet.decrypt(self._storage.get(key)))
        except (InvalidToken, ValueError):
            self._storage.delete(key)  # written with another App Secret: signed out
            return None

    def save(self, name: str, value: dict) -> None:
        self._storage.set(self._prefix + name, self._fernet.encrypt(json.dumps(value).encode()))

    def delete(self, name: str) -> None:
        if self._storage.exist(self._prefix + name):
            self._storage.delete(self._prefix + name)


class UserSignIn:
    """A user_access_token for one chat user, starting a sign-in when there is none."""

    def __init__(self, credentials: dict, user_id: Optional[str], storage: Any):
        if not user_id:
            raise UserAuthError("This credential uses per-user sign-in, but Dify did not say which user is calling the tool.")
        self.credentials = credentials
        self.storage = storage
        self.store = _UserTokenStore(storage, credentials, user_id)
        self.redirect_uri = (credentials.get("redirect_uri") or "").strip()
        items = (credentials.get("scopes") or "").replace(",", " ").split()
        self.scope = " ".join(dict.fromkeys(["offline_access", *items]))
        if not self.redirect_uri:
            raise UserAuthError(f"Per-user sign-in needs the Sign-in Callback URL ({PRODUCT} sign-in endpoint) in the credential.")

    def access_token(self) -> str:
        token = self.store.load("token")
        if token is None:
            token = self._finish_pending_sign_in()
        if token["expires_at"] - _EXPIRY_MARGIN > time.time():
            return token["access_token"]
        return self._refresh(token)

    def sign_out(self) -> bool:
        had_token = self.store.load("token") is not None
        pending = self.store.load("pending")
        if pending:
            self._forget_state(pending)
        self.store.delete("token")
        self.store.delete("pending")
        return had_token

    def expired(self) -> str:
        self.store.delete("token")
        return self._start_sign_in()

    def _finish_pending_sign_in(self) -> dict:
        pending = self.store.load("pending")
        if pending is None or pending["expires_at"] < time.time():
            if pending:
                self._forget_state(pending)
            raise SignInRequired(self._start_sign_in())
        callback = self._take_code(pending["state"])
        if callback is None:
            raise SignInRequired(
                f"Sign-in has not been completed yet. Ask the user to open this exact link, sign in with their {PRODUCT} "
                f"account, then tell you when they are done:\n{pending['link']}"
            )
        self.store.delete("pending")
        self._forget_state(pending)
        if callback.get("error"):
            raise UserAuthError(f"{PRODUCT} sign-in failed: {callback['error']}. Ask the user to try again.")
        try:
            payload = self._token(
                {"grant_type": "authorization_code", "code": callback["code"], "redirect_uri": self.redirect_uri, "code_verifier": pending["verifier"]}
            )
        except UserAuthError as e:
            if e.error != "invalid_grant":
                raise
            raise SignInRequired(self._start_sign_in(_EXPIRED_INTRO)) from e
        granted = set((payload.get("scope") or "").split())
        missing = [s for s in self.scope.split() if s != "offline_access" and s not in granted]
        if granted and missing:
            raise UserAuthError(
                f"The sign-in did not grant every permission this plugin needs ({', '.join(missing)}). Enable these user "
                f"token scopes for the app in the {PRODUCT} developer console (and release a new version), then sign in again."
            )
        return self._store_token(payload)

    def _start_sign_in(self, intro: Optional[str] = None) -> str:
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = f"{ACCOUNTS_HOST}/open-apis/authen/v1/authorize?" + urlencode(
            {
                "client_id": self.credentials.get("app_id", ""),
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "scope": self.scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "consent",
            }
        )
        expires_at = time.time() + _PENDING_TTL
        start = "".join(secrets.choice(_START_ALPHABET) for _ in range(_START_LENGTH))
        link = f"{self.redirect_uri}{'&' if '?' in self.redirect_uri else '?'}start={start}"
        self.store.save("pending", {"state": state, "verifier": verifier, "start": start, "link": link, "expires_at": expires_at})
        self.storage.set(_signin_key(state), json.dumps({"expires_at": expires_at, "url": url}).encode())
        self.storage.set(_start_key(start), json.dumps({"state": state}).encode())
        return (
            intro
            or f"The user has not signed in to {PRODUCT} yet. Give them this exact link to sign in with their own {PRODUCT} "
            "account (valid for 15 minutes), and call this tool again after they say they are done:\n"
        ) + link

    def _take_code(self, state: str) -> Optional[dict]:
        if not self.storage.exist(_code_key(state)):
            return None
        try:
            return json.loads(self.storage.get(_code_key(state)))
        except ValueError:
            return {"error": "the sign-in response could not be read"}

    def _forget_state(self, pending: dict) -> None:
        for key in (_signin_key(pending["state"]), _code_key(pending["state"]), _start_key(pending.get("start", ""))):
            if self.storage.exist(key):
                self.storage.delete(key)

    def _refresh(self, token: dict) -> str:
        refresh_token = token.get("refresh_token")
        if not refresh_token or token.get("refresh_expires_at", float("inf")) < time.time():
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in())
        try:
            payload = self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})
        except UserAuthError as e:
            if e.status not in (400, 401) and e.error != "invalid_grant":
                raise
            # Single-use refresh token: a concurrent call of the same user may have just used it.
            latest = self.store.load("token")
            if latest and latest.get("refresh_token") != refresh_token and latest["expires_at"] > time.time():
                return latest["access_token"]
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in()) from e
        return self._store_token(payload)["access_token"]

    def _store_token(self, payload: dict) -> dict:
        if not payload.get("access_token"):
            raise UserAuthError(f"{PRODUCT} returned no access token.")
        now = time.time()
        token = {
            "access_token": payload["access_token"],
            "refresh_token": payload.get("refresh_token"),
            "expires_at": now + int(payload.get("expires_in", 7200)),
        }
        if payload.get("refresh_token_expires_in"):
            token["refresh_expires_at"] = now + int(payload["refresh_token_expires_in"])
        self.store.save("token", token)
        return token

    def _token(self, data: dict) -> dict:
        body = {**data, "client_id": self.credentials.get("app_id", ""), "client_secret": self.credentials.get("app_secret", "")}
        try:
            response = httpx.post(f"{API_HOST}/open-apis/authen/v2/oauth/token", json=body, timeout=_TIMEOUT)
            payload = response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise UserAuthError(f"Could not reach {PRODUCT}: {e}") from e
        if response.status_code != 200 or payload.get("code", 0) != 0 or "error" in payload:
            detail = payload.get("error_description") or payload.get("msg") or payload.get("error") or response.text[:300]
            raise UserAuthError(f"{PRODUCT} sign-in failed ({response.status_code}): {detail}", response.status_code, payload.get("error"))
        return payload


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;color:#1f2937}}
h1{{font-size:1.4rem}}p{{line-height:1.6}}.note{{border-left:3px solid #d97706;padding-left:.75rem;color:#4b5563}}</style></head>
<body><h1>{title}</h1><p>{message}</p>{extra}</body></html>"""
# Someone could forward their own sign-in link; whoever opens it would connect their account to the sender's chat.
_NOT_YOU = (
    '<p class="note">Only continue if you started this sign-in yourself, from your own chat. If someone else sent you '
    'this link, <a href="{cancel}">cancel this sign-in</a> now and tell your administrator.</p>'
)


def handle_signin_callback(storage: Any, request: Any):
    """
    The "<PRODUCT> sign-in" endpoint: ?start=<id> redirects to the sign-in page; the platform's redirect back
    (?code=&state=) only stores the code for the tool to redeem. Returns a werkzeug Response.
    """
    from werkzeug import Response

    def page(title: str, message: str, status: int = 200, extra: str = "") -> Response:
        body = _PAGE.format(title=html.escape(title), message=html.escape(message), extra=extra)
        return Response(body, status=status, content_type="text/html; charset=utf-8")

    unknown = ("Sign-in link not recognized", "This sign-in link is invalid or was already used. Go back to the chat and ask again to get a new link.")
    expired = ("Sign-in link expired", "Go back to the chat and ask again to get a new link.")
    args = request.args
    if "start" in args:
        start = args.get("start", "")
        if not _valid_start(start) or not storage.exist(_start_key(start)):
            return page(*unknown, status=400)
        state = json.loads(storage.get(_start_key(start))).get("state", "")
        if not _valid_state(state) or not storage.exist(_signin_key(state)):
            return page(*unknown, status=400)
        issued = json.loads(storage.get(_signin_key(state)))
        if issued.get("expires_at", 0) < time.time() or not issued.get("url"):
            return page(*expired, status=400)
        return Response(status=302, headers={"Location": issued["url"], "Cache-Control": "no-store"})

    state = args.get("state", "")
    if not _valid_state(state) or not storage.exist(_signin_key(state)):
        return page(*unknown, status=400)
    if json.loads(storage.get(_signin_key(state))).get("expires_at", 0) < time.time():
        return page(*expired, status=400)
    if args.get("cancel"):
        storage.set(_code_key(state), json.dumps({"error": "the person who opened the link cancelled the sign-in"}).encode())
        return page("Sign-in cancelled", f"Your {PRODUCT} account was not connected. You can close this tab.")
    if args.get("error"):
        reason = (args.get("error_description") or args.get("error"))[:500]
        storage.set(_code_key(state), json.dumps({"error": reason}).encode())
        return page("Sign-in failed", f"{PRODUCT} reported: {reason}. Go back to the chat to try again.", status=400)
    code = args.get("code")
    if not code:
        return page("Sign-in failed", f"{PRODUCT} did not return an authorization code.", status=400)
    storage.set(_code_key(state), json.dumps({"code": code}).encode())
    cancel = "?" + urlencode({"state": state, "cancel": "1"})
    return page(
        "Signed in",
        "Go back to the chat now and say you are done: the sign-in has to be finished there within 5 minutes. "
        "You can close this tab.",
        extra=_NOT_YOU.format(cancel=html.escape(cancel)),
    )


# ── docx blocks -> Markdown ───────────────────────────────────────────

_HEADINGS = {3 + i: f"heading{i + 1}" for i in range(9)}
_TEXT_KEYS = {2: "text", 12: "bullet", 13: "ordered", 14: "code", 15: "quote", 17: "todo", **_HEADINGS}
_CODE_LANGUAGES = {1: "", 7: "bash", 8: "csharp", 9: "cpp", 10: "c", 12: "css", 22: "go", 24: "html", 28: "json", 29: "java", 30: "javascript", 32: "kotlin", 39: "markdown", 43: "php", 49: "python", 52: "ruby", 53: "rust", 56: "sql", 60: "shell", 61: "swift", 63: "typescript", 66: "xml", 67: "yaml"}


def _inline(elements: list[dict]) -> str:
    out = []
    for element in elements or []:
        if "text_run" in element:
            run = element["text_run"]
            text = run.get("content", "")
            style = run.get("text_element_style") or {}
            if style.get("inline_code"):
                text = f"`{text}`"
            else:
                if style.get("bold"):
                    text = f"**{text}**"
                if style.get("italic"):
                    text = f"*{text}*"
                if style.get("strikethrough"):
                    text = f"~~{text}~~"
            link = (style.get("link") or {}).get("url")
            if link:
                text = f"[{text}]({unquote(link)})"
            out.append(text)
        elif "mention_doc" in element:
            doc = element["mention_doc"]
            out.append(f"[{doc.get('title') or doc.get('url', '')}]({doc.get('url', '')})")
        elif "mention_user" in element:
            out.append(f"@{element['mention_user'].get('user_id', '')}")
        elif "equation" in element:
            out.append(f"${element['equation'].get('content', '').strip()}$")
    return "".join(out)


def _blocks_to_markdown(blocks: list[dict]) -> str:
    by_id = {b.get("block_id"): b for b in blocks}
    root = next((b for b in blocks if b.get("block_type") == 1), None)
    lines: list[str] = []

    def render(block_id: str, depth: int, ordered_index: list[int]) -> None:
        block = by_id.get(block_id)
        if not block:
            return
        kind = block.get("block_type")
        indent = "  " * depth
        key = _TEXT_KEYS.get(kind)
        child_depth = depth
        if key:
            body = block.get(key) or {}
            text = _inline(body.get("elements"))
            if kind in _HEADINGS:
                lines.append(f"{'#' * (kind - 2)} {text}")
            elif kind == 12:
                lines.append(f"{indent}- {text}")
                child_depth = depth + 1
            elif kind == 13:
                ordered_index[0] += 1
                lines.append(f"{indent}{ordered_index[0]}. {text}")
                child_depth = depth + 1
            elif kind == 14:
                language = _CODE_LANGUAGES.get((body.get("style") or {}).get("language"), "")
                lines.append(f"```{language}\n{text}\n```")
            elif kind == 15:
                lines.append(f"> {text}")
            elif kind == 17:
                done = (body.get("style") or {}).get("done")
                lines.append(f"{indent}- [{'x' if done else ' '}] {text}")
                child_depth = depth + 1
            else:
                lines.append(f"{indent}{text}" if depth else text)
        elif kind == 22:
            lines.append("---")
        elif kind == 27:
            lines.append(f"![image]({(block.get('image') or {}).get('token', '')})")
        elif kind == 31:
            table = block.get("table") or {}
            cols = int((table.get("property") or {}).get("column_size") or 1)
            cells = [_cell_text(by_id, cell_id) for cell_id in table.get("cells") or []]
            rows = [cells[i : i + cols] for i in range(0, len(cells), cols)]
            for i, row in enumerate(rows):
                lines.append("| " + " | ".join(row) + " |")
                if i == 0:
                    lines.append("|" + " --- |" * cols)
            return
        counter = [0]
        for child in block.get("children") or []:
            child_kind = (by_id.get(child) or {}).get("block_type")
            if child_kind != 13:
                counter = [0]
            render(child, child_depth, counter)

    if root:
        title = _inline(((root.get("page") or {}).get("elements")))
        if title:
            lines.append(f"# {title}")
        counter = [0]
        for child in root.get("children") or []:
            if (by_id.get(child) or {}).get("block_type") != 13:
                counter = [0]
            render(child, 0, counter)
    return "\n\n".join(line for line in lines if line is not None).strip() + "\n"


def _cell_text(by_id: dict, cell_id: str) -> str:
    cell = by_id.get(cell_id) or {}
    parts = []
    for child in cell.get("children") or []:
        block = by_id.get(child) or {}
        key = _TEXT_KEYS.get(block.get("block_type"))
        if key:
            parts.append(_inline((block.get(key) or {}).get("elements")))
    return " ".join(parts).replace("|", "\\|").replace("\n", " ")
