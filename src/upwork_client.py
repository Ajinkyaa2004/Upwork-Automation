import json
import os
import threading
import time
from urllib.parse import urlencode

import requests

from .config import config


class UpworkClient:
    AUTH_URL = "https://www.upwork.com/ab/account-security/oauth2/authorize"
    TOKEN_URL = "https://www.upwork.com/api/v3/oauth2/token"
    GRAPHQL_URL = "https://api.upwork.com/graphql"

    def __init__(self):
        self.access_token = None
        self.token_expires_at = 0
        self._lock = threading.Lock()

    # ---------- user login (authorization code flow) ----------
    @property
    def redirect_uri(self):
        return config.UPWORK_REDIRECT_URI or f"{config.PUBLIC_BASE_URL}/upwork/callback"

    @property
    def _omit_redirect(self):
        # UPWORK_REDIRECT_URI=omit: let Upwork use the key's registered
        # callback URL, whatever it is.
        return config.UPWORK_REDIRECT_URI.lower() == "omit"

    def authorization_url(self, state: str) -> str:
        params = {
            "response_type": "code",
            "client_id": config.UPWORK_CLIENT_ID,
            "state": state,
        }
        if not self._omit_redirect:
            params["redirect_uri"] = self.redirect_uri
        return f"{self.AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code: str):
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": config.UPWORK_CLIENT_ID,
            "client_secret": config.UPWORK_CLIENT_SECRET,
        }
        if not self._omit_redirect:
            data["redirect_uri"] = self.redirect_uri
        self._store(self._token_request(data))

    def is_user_connected(self) -> bool:
        return bool(self._load().get("refresh_token"))

    def _load(self) -> dict:
        try:
            with open(config.TOKEN_PATH) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _store(self, token_data: dict):
        saved = self._load()
        saved["access_token"] = token_data["access_token"]
        saved["expires_at"] = time.time() + int(token_data.get("expires_in", 86400))
        if token_data.get("refresh_token"):
            saved["refresh_token"] = token_data["refresh_token"]
        os.makedirs(os.path.dirname(config.TOKEN_PATH) or ".", exist_ok=True)
        tmp = config.TOKEN_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(saved, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, config.TOKEN_PATH)
        self.access_token = saved["access_token"]
        self.token_expires_at = saved["expires_at"]

    def _token_request(self, data: dict) -> dict:
        resp = requests.post(self.TOKEN_URL, data=data, timeout=30)
        if resp.status_code >= 400:
            raise RuntimeError(f"Upwork token request failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json()

    # ---------- access token ----------
    def _get_access_token(self):
        with self._lock:
            if self.access_token and time.time() < self.token_expires_at - 60:
                return self.access_token

            saved = self._load()
            if saved.get("refresh_token"):
                # Logged-in user token: can read and send in that user's inbox.
                if saved.get("access_token") and time.time() < saved.get("expires_at", 0) - 60:
                    self.access_token = saved["access_token"]
                    self.token_expires_at = saved["expires_at"]
                    return self.access_token
                self._store(self._token_request({
                    "grant_type": "refresh_token",
                    "refresh_token": saved["refresh_token"],
                    "client_id": config.UPWORK_CLIENT_ID,
                    "client_secret": config.UPWORK_CLIENT_SECRET,
                }))
                return self.access_token

            # Fallback: company-level key, which cannot see a user's messages.
            token_data = self._token_request({
                "grant_type": "client_credentials",
                "client_id": config.UPWORK_CLIENT_ID,
                "client_secret": config.UPWORK_CLIENT_SECRET,
            })
            self.access_token = token_data["access_token"]
            self.token_expires_at = time.time() + int(token_data.get("expires_in", 86400))
            return self.access_token

    def graphql(self, query: str, variables: dict = None, tenant: str = None):
        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        tenant = tenant or config.UPWORK_TENANT_ID
        if tenant:
            headers["X-Upwork-API-TenantId"] = tenant

        payload = {"query": query}
        if variables:
            payload["variables"] = variables

        resp = requests.post(self.GRAPHQL_URL, json=payload, headers=headers, timeout=60)
        resp.raise_for_status()
        result = resp.json()
        if "errors" in result:
            raise Exception(f"GraphQL errors: {result['errors']}")
        return result.get("data")

    def get_company_selector(self):
        query = """
        query {
          companySelector {
            items {
              title
              organizationId
            }
          }
        }
        """
        return self.graphql(query)

    def list_rooms(self, limit: int = 20, tenant: str = None):
        query = """
        query ListRooms($pagination: Pagination) {
          roomList(pagination: $pagination, sortOrder: DESC) {
            edges {
              node {
                id
                roomName
                topic
                numUnread
                lastVisitedDateTime
              }
            }
          }
        }
        """
        variables = {"pagination": {"first": limit}}
        return self.graphql(query, variables, tenant=tenant)

    # Upwork has changed where roomStories takes its paging argument; try the
    # known shapes once and remember the one the API accepts.
    _STORY_VARIANTS = [
        ("""query RoomStories($filter: RoomStoryFilter!, $pagination: Pagination) {
              roomStories(filter: $filter, pagination: $pagination) {
                edges { node { id message createdDateTime user { id name } } }
                pageInfo { hasNextPage endCursor }
              }
            }""", True),
        ("""query RoomStories($filter: RoomStoryFilter!) {
              roomStories(filter: $filter) {
                edges { node { id message createdDateTime user { id name } } }
              }
            }""", False),
        ("""query RoomStories($filter: RoomStoryFilter!) {
              roomStories(filter: $filter) {
                edges { node { id message createdDateTime } }
              }
            }""", False),
    ]
    _story_variant = None

    @staticmethod
    def _story_time(edge):
        t = (edge.get("node") or {}).get("createdDateTime")
        try:
            return float(t)
        except (TypeError, ValueError):
            return str(t or "")

    def get_room_stories(self, room_id: str, limit: int = 20, tenant: str = None):
        """Latest `limit` messages of a room, newest first."""
        variants = ([self._STORY_VARIANTS[self._story_variant]] if self._story_variant is not None
                    else self._STORY_VARIANTS)
        last_err = None
        for query, paged in variants:
            try:
                edges, after = [], None
                for _ in range(20 if paged else 1):  # safety cap on pages
                    variables = {"filter": {"roomId_eq": room_id}}
                    if paged:
                        variables["pagination"] = {"first": 50, **({"after": after} if after else {})}
                    data = self.graphql(query, variables, tenant=tenant)["roomStories"]
                    edges.extend(data.get("edges") or [])
                    info = data.get("pageInfo") or {}
                    if not (paged and info.get("hasNextPage") and info.get("endCursor")):
                        break
                    after = info["endCursor"]
            except Exception as e:
                if "ValidationError" in str(e) or "FieldUndefined" in str(e) or "not defined" in str(e):
                    last_err = e
                    continue
                raise
            if self._story_variant is None:
                self._story_variant = self._STORY_VARIANTS.index((query, paged))
                print(f"roomStories: using query variant {self._story_variant}")
            # Sort by time ourselves so we never depend on Upwork's ordering.
            types = {type(self._story_time(e)) for e in edges}
            if len(types) == 1:
                edges.sort(key=self._story_time, reverse=True)
            return {"roomStories": {"edges": edges[:limit]}}
        raise last_err or RuntimeError("No roomStories query variant worked")

    def send_message(self, room_id: str, message: str):
        mutation = """
        mutation SendRoomMessage($input: RoomStoryCreateInputV2!) {
          createRoomStoryV2(input: $input) {
            id
            message
          }
        }
        """
        variables = {
            "input": {
                "roomId": room_id,
                "message": message
            }
        }
        return self.graphql(mutation, variables)


upwork = UpworkClient()
