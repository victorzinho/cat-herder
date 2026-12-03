from collections.abc import Callable
from functools import cached_property
from typing import Any, cast

import httpx

from cat_herder.sources.errors import SourceError, SourceUnreachable

type JsonObject = dict[str, Any]

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 30
# The REST APIs a client can call: the platform's, for issues, and Jira Software's, for boards and sprints.
PLATFORM_API = 'api/3'
SOFTWARE_API = 'agile/1.0'


class JiraNotFound(SourceError):
    """Jira answered 404: what was asked for doesn't exist, or can't be seen with these credentials."""


class JiraClient:
    """One of Jira Cloud's REST APIs, PLATFORM_API by default, raising source exceptions instead of httpx's."""

    def __init__(
        self,
        url: str,
        credentials: Callable[[], tuple[str, str]],
        transport: httpx.BaseTransport | None = None,
        api: str = PLATFORM_API,
    ) -> None:
        self._credentials = credentials
        self._auth: httpx.BasicAuth | None = None
        self._base_url = f'{url.rstrip("/")}/rest/{api}/'
        self._transport = transport

    def get(self, path: str, params: dict[str, str | int] | None = None) -> JsonObject:
        return self._send(self._http.build_request('GET', path, params=params))

    def get_list(self, path: str) -> list[JsonObject]:
        return self._send(self._http.build_request('GET', path))

    def post(self, path: str, body: JsonObject) -> JsonObject:
        return self._send(self._http.build_request('POST', path, json=body))

    def put(self, path: str, body: JsonObject) -> JsonObject:
        return self._send(self._http.build_request('PUT', path, json=body))

    def delete(self, path: str) -> JsonObject:
        return self._send(self._http.build_request('DELETE', path))

    @cached_property
    def _http(self) -> httpx.Client:
        # Created on the first request, as creating it takes tens of milliseconds.
        return httpx.Client(
            base_url=self._base_url,
            headers={'Accept': 'application/json'},
            timeout=httpx.Timeout(READ_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            transport=self._transport,
        )

    def _send(self, request: httpx.Request) -> Any:
        described = f'{request.method} {request.url}'
        self._auth = self._auth or httpx.BasicAuth(*self._credentials())
        try:
            response = self._http.send(request, auth=self._auth)
        except (httpx.NetworkError, httpx.TimeoutException, httpx.ProxyError) as error:
            raise SourceUnreachable(f'{described}: {error}') from error
        except httpx.HTTPError as error:
            raise SourceError(f'{described}: {error!r}') from error
        if response.status_code == 404:
            raise JiraNotFound(f'{described}: HTTP 404 {_error_detail(response)}')
        if response.is_error:
            raise SourceError(f'{described}: HTTP {response.status_code} {_error_detail(response)}')
        return response.json() if response.content else {}


def _error_detail(response: httpx.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        return response.text[:500]
    if not isinstance(body, dict):
        return response.text[:500]
    errors = cast(JsonObject, body)
    messages: list[Any] = [*errors.get('errorMessages', []), *errors.get('errors', {}).values()]
    return '; '.join(str(message) for message in messages) or response.text[:500]
