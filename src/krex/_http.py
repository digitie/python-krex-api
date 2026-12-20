"""한국도로공사 API용 HTTP 헬퍼."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import quote, quote_plus

from pydantic import BaseModel

from ._convert import normalize_items, to_int_or_none
from ._httpx import send_after_token
from ._ratelimit import AsyncTokenBucket
from .exceptions import (
    KrexAuthError,
    KrexBadRequestError,
    KrexConfigError,
    KrexConnectionError,
    KrexError,
    KrexInvalidParameterError,
    KrexMissingParameterError,
    KrexNotFoundError,
    KrexParseError,
    KrexPartialParseError,
    KrexQuotaExceededError,
    KrexSchemaDriftError,
    KrexServerError,
    KrexServiceUnavailableError,
    KrexTimeoutError,
)

_MAX_BACKOFF_SECONDS = 30.0
_SHELTER_LIMITS = {"std_header": 512 * 1024, "std_rows": 10 * 1024 * 1024}


def _default_user_agent() -> str:
    try:
        return f"python-krex-api/{version('python-krex-api')}"
    except PackageNotFoundError:  # 설치되지 않은 소스 트리에서 import한 경우
        return "python-krex-api"


DEFAULT_USER_AGENT = _default_user_agent()
"""라이브러리가 직접 만드는 session의 User-Agent.

data.ex.co.kr WAF가 2026-10-08부터 흔한 HTTP 라이브러리 기본값(`python-httpx/*`, `curl/*`)을
`400 Request Blocked`로 막는다. 호출자가 넘긴 session은 그 설정(헤더 포함)을 그대로 쓴다.
"""
_KEY_QUERY = re.compile(r"(?i)([?&](?:key|servicekey)=)[^&\s\"'<>)\]]+")


class _KeyLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _KEY_QUERY.sub(r"\1<REDACTED>", record.getMessage())
        record.args = ()
        return True


_KEY_LOG_FILTER = _KeyLogFilter()
for _logger_name in (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
):
    logging.getLogger(_logger_name).addFilter(_KEY_LOG_FILTER)


def _load_httpx() -> Any:
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise KrexConfigError("httpx is required; install python-krex-api dependencies") from exc
    return httpx


@dataclass(frozen=True, slots=True)
class NormalizedPayload:
    items: list[dict[str, Any]]
    page_no: int | None
    num_of_rows: int | None
    total_count: int | None
    raw: dict[str, Any]


DEFAULT_MAX_RPS: float = 5.0
"""기본 요청 속도. 버스트를 허용하지 않는 capacity=1을 사용한다."""


@dataclass(slots=True)
class KrexHttp:
    ex_api_key: str | None = field(default=None, repr=False)
    go_api_key: str | None = field(default=None, repr=False)
    timeout: float = 10.0
    max_retries: int = 2
    retry_backoff: float = 0.5
    session: Any | None = field(default=None, repr=False)
    ex_base_url: str = "https://data.ex.co.kr"
    max_rps: float = DEFAULT_MAX_RPS
    """초당 요청 상한. krex의 제약은 일일 한도가 아니라 TPS다(기본 5)."""
    rate_limiter: AsyncTokenBucket | None = None
    _closed: bool = field(default=False, init=False, repr=False)
    _owns_session: bool = field(default=False, init=False, repr=False)
    _diagnostics: ContextVar[dict[str, Any] | None] = field(
        default_factory=lambda: ContextVar("krex_diagnostics", default=None), init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.ex_api_key = normalize_api_key(self.ex_api_key)
        self.go_api_key = normalize_api_key(self.go_api_key)
        if self.rate_limiter is None:
            self.rate_limiter = AsyncTokenBucket(self.max_rps, capacity=1)
        if self.session is not None and not inspect.iscoroutinefunction(self.session.get):
            raise TypeError("session must provide an async get method")
        self._owns_session = self.session is None

    @property
    def last_request(self) -> dict[str, Any] | None:
        return (self._diagnostics.get() or {}).get("request")

    @last_request.setter
    def last_request(self, value: dict[str, Any] | None) -> None:
        self._diagnostics.set({**(self._diagnostics.get() or {}), "request": value})

    @property
    def last_response(self) -> dict[str, Any] | None:
        return (self._diagnostics.get() or {}).get("response")

    @last_response.setter
    def last_response(self, value: dict[str, Any] | None) -> None:
        self._diagnostics.set({**(self._diagnostics.get() or {}), "response": value})

    @contextmanager
    def capture_calls(self) -> Iterator[None]:
        """현재 진단 호출을 격리하고 취소·예외 시에도 복구한다."""
        token = self._diagnostics.set(None)
        try:
            yield
        finally:
            self._diagnostics.reset(token)

    def protect_error(self, exc: KrexError) -> None:
        """오류 종류를 판별한 후 외부 표시와 첨부 응답에서 키를 제거한다."""
        secrets = (self.ex_api_key, self.go_api_key)
        exc.message = _redact_secrets(str(exc), secrets)
        exc.args = (exc.message,)
        if exc.code is not None:
            exc.code = _redact_secrets(exc.code, secrets)
        exc.response = _redact_payload(exc.response, secrets)
        exc.params = _redact_payload(exc.params, secrets)
        if exc.url is not None:
            exc.url = _redact_secrets(exc.url, secrets)
        if isinstance(exc, KrexPartialParseError):
            exc.items = tuple(_redact_payload(item, secrets) for item in exc.items)

    async def get_shelter_download(self, columns: list[str]) -> NormalizedPayload:
        """포털의 전국졸음쉼터표준데이터 내려받기 절차. 서비스키를 전송하지 않는다."""
        base = "https://www.data.go.kr/download/"
        header = await self._get(
            base + "columList.json", {"pk": "15028203", "ext": "JSON"}, provider="std_header"
        )
        table = header.raw.get("tableVO")
        count = header.raw.get("totalCount")
        if (
            not isinstance(table, dict)
            or table.get("svcTableNm") != "tn_pubr_public_drowsy_shelter_svc"
            or not isinstance(table.get("colNmList"), list)
            or not all(key in table["colNmList"] for key in columns)
            or type(count) is not int
            or not 0 < count <= 10000
        ):
            raise KrexParseError("전국졸음쉼터표준데이터 표 정의 또는 전체 건수 오류")
        query = {
            "publicDataPk": "15028203", "colNmList": columns, "totalCount": count,
            "svcTableNm": table["svcTableNm"], "perPage": 10000, "page": 1,
        }
        return await self._get(base + "standard.json", query, provider="std_rows")

    async def get_ex(self, path: str, params: dict[str, Any] | None = None) -> NormalizedPayload:
        key = normalize_api_key(self.ex_api_key)
        if not key:
            raise KrexAuthError("KEX_EX_API_KEY is not set and ex_api_key was not provided")
        query = dict(params) if params else {}
        query["key"] = key
        query["type"] = "json"
        url = f"{self.ex_base_url.rstrip('/')}/{path.lstrip('/')}"
        return await self._get(url, query, provider="ex")

    async def get_go(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        standard: bool = False,
    ) -> NormalizedPayload:
        key = normalize_api_key(self.go_api_key)
        if not key:
            raise KrexAuthError("DATA_GO_KR_SERVICE_KEY is not set and go_api_key was not provided")
        query = dict(params) if params else {}
        query["serviceKey"] = key
        query["type" if standard else "_type"] = "json"
        return await self._get(url, query, provider="go")

    async def _public_download(self, url: str, params: dict[str, Any], limit: int) -> Any:
        """기본 인증·헤더·쿼리·쿠키를 합치지 않고 지정된 URL만 요청한다."""
        httpx = _load_httpx()
        if not isinstance(self.session, httpx.AsyncClient) or any(
            self.session.event_hooks.values()
        ):
            raise KrexConfigError("공개 다운로드에는 이벤트 훅 없는 HTTPX AsyncClient가 필요합니다")
        request = httpx.Request(
            "GET", url, params=params,
            headers={"Accept-Encoding": "identity", "User-Agent": DEFAULT_USER_AGENT},
            extensions={"timeout": httpx.Timeout(self.timeout).as_dict()},
        )
        response = await self.session.send(request, auth=None, follow_redirects=False, stream=True)
        try:
            status = response.status_code
            if not 200 <= status < 300:
                retry = response.headers.get("Retry-After")
                headers = {"Retry-After": retry} if retry else {}
                return httpx.Response(status, headers=headers, content=b"")
            # 압축 해제 과정에서 상한보다 큰 단일 청크가 생성되는 것도 막는다.
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise KrexParseError("졸음쉼터 압축 응답 거부")
            body = bytearray()
            if response.is_stream_consumed:
                if len(response.content) > limit:
                    raise KrexParseError("졸음쉼터 응답 용량 초과")
                return httpx.Response(status, content=response.content)
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > limit:
                    raise KrexParseError("졸음쉼터 응답 용량 초과")
                body.extend(chunk)
            return httpx.Response(status, content=bytes(body))
        finally:
            await response.aclose()

    async def _get(self, url: str, params: dict[str, Any], *, provider: str) -> NormalizedPayload:
        if self._closed:
            raise RuntimeError("Krex transport is closed")
        httpx = _load_httpx()
        self._validate_auth(httpx)
        attempts = max(0, self.max_retries) + 1
        self.last_request = {"method": "GET", "url": url, "query": _mask_params(params)}
        self.last_response = None
        if self.session is None:
            self.session = httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
                headers={"User-Agent": DEFAULT_USER_AGENT},
            )
        secrets = (self.ex_api_key, self.go_api_key)
        try:
            for attempt in range(attempts):
                assert self.rate_limiter is not None
                await self.rate_limiter.acquire()
                if self._closed:
                    raise RuntimeError("Krex transport is closed")
                self._validate_auth(httpx)
                try:
                    if provider in _SHELTER_LIMITS:
                        response = await self._public_download(
                            url, params, _SHELTER_LIMITS[provider]
                        )
                    elif isinstance(self.session, httpx.AsyncClient):
                        request = self.session.build_request(
                            "GET", url, params=params, timeout=self.timeout
                        )
                        response = await send_after_token(self.session, request, self.rate_limiter)
                    else:
                        response = await self.session.get(url, params=params, timeout=self.timeout)
                except httpx.TooManyRedirects as exc:
                    raise KrexConnectionError(
                        _redact_secrets(str(exc), secrets), url=url, params=_mask_params(params)
                    ) from None
                except httpx.HTTPError as exc:
                    error_type = (
                        KrexTimeoutError
                        if isinstance(exc, httpx.TimeoutException)
                        else KrexConnectionError
                    )
                    if attempt < attempts - 1:
                        await self._sleep_before_retry(attempt)
                        continue
                    raise error_type(
                        _redact_secrets(str(exc), secrets), url=url, params=_mask_params(params)
                    ) from None
                if 500 <= response.status_code < 600 and attempt < attempts - 1:
                    await self._sleep_before_retry(attempt)
                    continue
                return self._raise_for_response(response, provider=provider, params=params, url=url)
        except KrexError as exc:
            self.protect_error(exc)
            raise exc from None
        raise KrexServerError("request failed after retries", url=url, params=_mask_params(params))

    def _validate_auth(self, httpx: Any) -> None:
        if isinstance(self.session, httpx.AsyncClient):
            auth = self.session.auth
            if auth is not None and type(auth) not in {httpx.Auth, httpx.BasicAuth}:
                raise TypeError("session auth must not send additional authentication requests")

    async def _sleep_before_retry(self, attempt: int) -> None:
        if self.retry_backoff > 0:
            await asyncio.sleep(min(self.retry_backoff * (2**attempt), _MAX_BACKOFF_SECONDS))

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            if self._owns_session and self.session is not None:
                await self.session.aclose()

    async def __aenter__(self) -> KrexHttp:
        return self

    async def __aexit__(self, *_exc_info: Any) -> None:
        await self.aclose()

    def _raise_for_response(
        self,
        response: Any,
        *,
        provider: str,
        params: dict[str, Any],
        url: str | None = None,
    ) -> NormalizedPayload:
        status = int(response.status_code)
        masked_params = _mask_params(params)
        headers = _response_headers(response)
        secrets = (self.ex_api_key, self.go_api_key)
        endpoint = url or str((self.last_request or {}).get("url") or "")
        err_url = endpoint or None
        public = provider in _SHELTER_LIMITS
        body_preview = "" if public else _redact_secrets(response.text, secrets)[:200]
        if status in (401, 403):
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexAuthError(
                f"HTTP {status}: {body_preview}",
                http_status=status,
                url=err_url,
                params=masked_params,
            )
        if status == 400:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexBadRequestError(
                body_preview,
                http_status=status,
                url=err_url,
                params=masked_params,
            )
        if status == 404:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexBadRequestError(
                "endpoint not found",
                http_status=status,
                url=err_url,
                params=masked_params,
            )
        if status == 429:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexQuotaExceededError(
                body_preview,
                http_status=status,
                retry_after=_parse_retry_after(headers),
                url=err_url,
                params=masked_params,
            )
        if 400 <= status < 500:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexBadRequestError(
                f"HTTP {status}: {body_preview}",
                http_status=status,
                url=err_url,
                params=masked_params,
            )
        if 500 <= status < 600:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexServerError(
                f"HTTP {status}: {body_preview}",
                http_status=status,
                url=err_url,
                params=masked_params,
            )
        if status < 200 or status >= 300:
            self.last_response = _debug_response(status, headers, body_preview)
            raise KrexError(
                f"HTTP {status}: {body_preview}",
                http_status=status,
                url=err_url,
                params=masked_params,
            )

        try:
            payload = response.json()
        except (ValueError, RecursionError) as exc:
            if public:
                raise KrexParseError("졸음쉼터 JSON 형식 오류") from None
            self.last_response = _debug_response(status, headers, body_preview)
            if provider == "go":
                _maybe_raise_go_xml_error(
                    response.text,
                    body_preview=body_preview,
                    params=masked_params,
                    url=err_url,
                    http_status=status,
                )
            raise KrexParseError(
                f"JSON parse failure: {exc}",
                http_status=status,
                url=err_url,
                params=masked_params,
            ) from exc
        if provider == "std_header":
            if not isinstance(payload, dict):
                raise KrexParseError("졸음쉼터 표 정의 형식 오류")
            return NormalizedPayload([], None, None, None, payload)
        if provider == "std_rows":
            if (
                not isinstance(payload, list)
                or len(payload) != params["totalCount"]
                or not all(isinstance(row, dict) for row in payload)
            ):
                raise KrexParseError("졸음쉼터 응답 형식 또는 전체 건수 불일치")
            self.last_response = _debug_response(status, {}, {"totalCount": len(payload)})
            return NormalizedPayload(payload, 1, len(payload), len(payload), {})
        self.last_response = _debug_response(status, headers, _redact_payload(payload, secrets))
        if not isinstance(payload, dict):
            raise KrexParseError(
                "response JSON must be an object",
                response=payload,
                http_status=status,
                url=err_url,
                params=masked_params,
            )

        if provider == "go" or "response" in payload:
            return _normalize_go_payload(payload, params=masked_params, endpoint=endpoint)
        return _normalize_ex_payload(payload, params=masked_params, endpoint=endpoint)


def _normalize_ex_payload(
    payload: dict[str, Any], *, params: dict[str, Any], endpoint: str = ""
) -> NormalizedPayload:
    if "code" in payload:
        code = str(payload.get("code"))
    elif "resultCode" in payload:
        code = str(payload.get("resultCode"))
    else:
        code = "SUCCESS"
    message = str(payload.get("message") or payload.get("resultMsg") or "")
    err_url = endpoint or None
    if code not in {"SUCCESS", "INFO-000", "00"}:
        _raise_ex_code(code, message, payload, params, url=err_url)

    raw_items = _ex_items(payload)
    try:
        items = normalize_items(raw_items, "items")
    except TypeError as exc:
        raise KrexParseError(str(exc), response=payload, url=err_url, params=params) from exc
    try:
        page_no = to_int_or_none(payload.get("pageNo"))
        num_of_rows = to_int_or_none(payload.get("numOfRows"))
        total_count = to_int_or_none(_first_present(payload, "count", "totalCount"))
    except ValueError as exc:
        raise KrexParseError(str(exc), response=payload, url=err_url, params=params) from exc
    _check_envelope(
        items, total_count, page_no, num_of_rows,
        params=params, endpoint=endpoint, list_keys=_EX_LIST_KEYS, present=sorted(payload),
    )
    return NormalizedPayload(
        items=items,
        page_no=page_no,
        num_of_rows=num_of_rows,
        total_count=total_count,
        raw=payload,
    )


def _normalize_go_payload(
    payload: dict[str, Any], *, params: dict[str, Any], endpoint: str = ""
) -> NormalizedPayload:
    err_url = endpoint or None
    try:
        response = payload.get("response", payload)
        header = response["header"]
    except (KeyError, TypeError) as exc:
        raise KrexParseError(
            "data.go.kr response did not contain response.header",
            response=payload,
            url=err_url,
            params=params,
        ) from exc
    if not isinstance(header, dict):
        raise KrexParseError(
            "data.go.kr header must be an object",
            response=payload,
            url=err_url,
            params=params,
        )

    code = str(header.get("resultCode", ""))
    message = str(header.get("resultMsg", ""))
    if code != "00":
        _raise_go_code(code, message, payload, params, url=err_url)

    body = response.get("body", {})
    if not isinstance(body, dict):
        raise KrexParseError(
            "data.go.kr header/body must be objects",
            response=payload,
            url=err_url,
            params=params,
        )

    raw_items = body.get("items", [])
    if isinstance(raw_items, dict) and "item" in raw_items:
        raw_items = raw_items["item"]
    try:
        items = normalize_items(raw_items, "response.body.items")
    except TypeError as exc:
        raise KrexParseError(str(exc), response=payload, url=err_url, params=params) from exc
    try:
        page_no = to_int_or_none(body.get("pageNo"))
        num_of_rows = to_int_or_none(body.get("numOfRows"))
        total_count = to_int_or_none(body.get("totalCount"))
    except ValueError as exc:
        raise KrexParseError(str(exc), response=payload, url=err_url, params=params) from exc
    _check_envelope(
        items, total_count, page_no, num_of_rows,
        params=params, endpoint=endpoint, list_keys=("items",), present=sorted(body),
    )
    return NormalizedPayload(
        items=items,
        page_no=page_no,
        num_of_rows=num_of_rows,
        total_count=total_count,
        raw=payload,
    )


_EX_LIST_KEYS = ("list", "List", "data", "items", "item", "realTimeSMSList")


def _check_envelope(
    items: list[dict[str, Any]],
    total_count: int | None,
    page_no: int | None,
    num_of_rows: int | None,
    *,
    params: dict[str, Any],
    endpoint: str,
    list_keys: tuple[str, ...],
    present: list[str],
) -> None:
    """성공 코드·양수 건수인데 선언 범위 안의 페이지가 비었으면 envelope 형식 변경이다.

    목록 키가 없거나(`list` 이름 변경), `null`·`""`·`[]`로 와도 `(pageNo-1)*numOfRows < 건수`면
    행이 있어야 한다. 마지막 페이지 너머의 빈 페이지만 정상 빈 결과다. 데이터가 없으므로
    `schema_drift` 모드와 무관하게 늘 예외다(`response`는 싣지 않는다).
    """
    if items or not total_count or total_count <= 0:
        return
    try:
        size = num_of_rows or to_int_or_none(params.get("numOfRows"))
        page = page_no or to_int_or_none(params.get("pageNo")) or 1
    except ValueError:
        size, page = None, 1
    if size and (page - 1) * size >= total_count:
        return
    shown = ", ".join(present[: KrexSchemaDriftError.MAX_UNKNOWN_KEYS]) or "-"
    raise KrexSchemaDriftError(
        f"schema drift at {endpoint or '(envelope)'}: count={total_count} but page {page} "
        f"has no rows (list keys {'/'.join(list_keys)} absent or empty; keys: {shown})",
        endpoint=endpoint,
        missing_fields={"items": list_keys},
        unknown_keys=tuple(present[: KrexSchemaDriftError.MAX_UNKNOWN_KEYS]),
        code="ENVELOPE_DRIFT",
        params=params,
    )
_EX_META_KEYS = frozenset({"code", "message", "count", "pageNo", "numOfRows", "pageSize"})


def _ex_items(payload: dict[str, Any]) -> Any:
    for key in _EX_LIST_KEYS:
        value = payload.get(key)
        if value is not None:
            return value
    candidates = [
        value
        for key, value in payload.items()
        if key not in _EX_META_KEYS and isinstance(value, list)
    ]
    if len(candidates) > 1:
        raise KrexParseError(
            "ambiguous EX payload: multiple top-level list fields", response=payload
        )
    return candidates[0] if candidates else []


def _first_present(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return None


def _raise_ex_code(
    code: str,
    message: str,
    payload: dict[str, Any],
    params: dict[str, Any],
    *,
    url: str | None = None,
    http_status: int | None = None,
) -> None:
    text = f"data.ex.co.kr returned {code}: {message}"
    kwargs: dict[str, Any] = {
        "code": code,
        "response": payload,
        "url": url,
        "params": params,
        "http_status": http_status,
    }
    if code in {"INVALID_KEY", "EXPIRED_KEY", "NO_REGISTERED_KEY"}:
        raise KrexAuthError(text, **kwargs)
    if code == "EXCEEDED_LIMIT":
        raise KrexQuotaExceededError(text, **kwargs)
    if code == "INVALID_REQUEST_PARAMETER":
        raise KrexMissingParameterError(text, **kwargs)
    if code == "INVALID_PARAMETER_VALUE":
        raise KrexInvalidParameterError(text, **kwargs)
    if code == "NO_DATA":
        raise KrexNotFoundError(text, **kwargs)
    if code in {"SERVICE_TIMEOUT", "SERVICE_UNAVAILABLE"}:
        raise KrexServiceUnavailableError(text, **kwargs)
    if code == "SYSTEM_ERROR":
        raise KrexServerError(text, **kwargs)
    raise KrexError(text, **kwargs)


def _raise_go_code(
    code: str,
    message: str,
    payload: dict[str, Any],
    params: dict[str, Any],
    *,
    url: str | None = None,
    http_status: int | None = None,
) -> None:
    text = f"data.go.kr returned {code}: {message}"
    kwargs: dict[str, Any] = {
        "code": code,
        "response": payload,
        "url": url,
        "params": params,
        "http_status": http_status,
    }
    if code in {"01", "02", "04"}:
        raise KrexServerError(text, **kwargs)
    if code == "03":
        raise KrexNotFoundError(text, **kwargs)
    if code == "05":
        raise KrexServiceUnavailableError(text, **kwargs)
    if code == "10":
        raise KrexInvalidParameterError(text, **kwargs)
    if code == "11":
        raise KrexMissingParameterError(text, **kwargs)
    if code == "12":
        raise KrexBadRequestError(text, **kwargs)
    if code in {"20", "21", "30", "31", "32", "33"}:
        raise KrexAuthError(text, **kwargs)
    if code == "22":
        raise KrexQuotaExceededError(text, **kwargs)
    raise KrexError(text, **kwargs)


def _maybe_raise_go_xml_error(
    text: str,
    *,
    body_preview: str,
    params: dict[str, Any],
    url: str | None,
    http_status: int,
) -> None:
    stripped = text.lstrip()
    if not stripped.startswith("<"):
        return
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError:
        return
    code = _xml_text(root, "returnReasonCode") or _xml_text(root, "resultCode")
    if not code or code == "00":
        return
    message = (
        _xml_text(root, "returnAuthMsg")
        or _xml_text(root, "errMsg")
        or _xml_text(root, "resultMsg")
        or ""
    )
    _raise_go_code(
        code,
        message,
        {"xml": body_preview},
        params,
        url=url,
        http_status=http_status,
    )


def _xml_text(root: ET.Element, tag_name: str) -> str | None:
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == tag_name and elem.text and elem.text.strip():
            return elem.text.strip()
    return None


def _parse_retry_after(headers: dict[str, str]) -> int | None:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            text = value.strip()
            if text.isascii() and text.isdigit():
                return int(text)
            return None
    return None


def _mask_value(value: str) -> str:
    return "<REDACTED>"


def _mask_params(params: dict[str, Any]) -> dict[str, Any]:
    masked = dict(params)
    for key in ("key", "serviceKey"):
        if key in masked:
            masked[key] = _mask_value(str(masked[key]))
    return masked


def _redact_secrets(text: str, secrets: tuple[str | None, ...]) -> str:
    variants = {
        value
        for secret in secrets
        if secret
        for value in (secret, quote(secret, safe=""), quote_plus(secret))
    }
    for value in sorted(variants, key=len, reverse=True):
        text = text.replace(value, "<REDACTED>")
    return text


def _redact_payload(value: Any, secrets: tuple[str | None, ...]) -> Any:
    if isinstance(value, Enum):
        return value
    if isinstance(value, BaseModel):
        return value.model_copy(
            update={
                name: _redact_payload(getattr(value, name), secrets)
                for name in type(value).model_fields
            }
        )
    if isinstance(value, dict):
        return {key: _redact_payload(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_payload(item, secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_payload(item, secrets) for item in value)
    if isinstance(value, str):
        return _redact_secrets(value, secrets)
    return value


def normalize_api_key(value: str | None) -> str | None:
    """복사/붙여넣기 과정에서 섞인 모든 공백 문자를 제거합니다."""

    if value is None:
        return None
    normalized = "".join(str(value).split())
    return normalized or None


def _response_headers(response: Any) -> dict[str, str]:
    headers = getattr(response, "headers", {})
    if not headers:
        return {}
    return {str(key): str(value) for key, value in dict(headers).items()}


def _debug_response(status_code: int, headers: dict[str, str], body: Any) -> dict[str, Any]:
    return {"status_code": status_code, "headers": headers, "body": body}
