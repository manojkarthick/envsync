"""1Password SDK backend for managing Document items."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Coroutine
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any, TypeVar

from onepassword import (
    Client,
    DesktopAuth,
    DocumentCreateParams,
    ItemCategory,
    ItemCreateParams,
    ItemListFilterByState,
    ItemListFilterByStateInner,
    VaultOverview,
    VaultType,
)

T = TypeVar("T")

try:
    _INTEGRATION_VERSION = f"v{version('envsync')}"
except PackageNotFoundError:
    _INTEGRATION_VERSION = "v0.1.0"  # x-release-please-version


class OpError(RuntimeError):
    """Raised when a 1Password SDK operation fails."""


@dataclass(frozen=True)
class DocumentItem:
    id: str
    title: str
    vault_id: str
    vault_name: str
    updated_at: str

    def split_title(self) -> tuple[str, str] | None:
        """Split `<repo>:<relpath>` into `(repo, relpath)`, or None if malformed."""
        if ":" not in self.title:
            return None
        repo, relpath = self.title.split(":", 1)
        if not repo or not relpath:
            return None
        return repo, relpath


class OpClient:
    """Synchronous facade over the async `onepassword-sdk` client."""

    def __init__(
        self,
        *,
        account: str | None = None,
        vault: str | None = None,
        tag: str = "envsync",
        service_account_token: str | None = None,
    ) -> None:
        self.account = account
        self.vault = vault
        self.tag = tag
        self._service_account_token = service_account_token
        self._runner: asyncio.Runner | None = None
        self._client: Client | None = None
        self._vaults_cache: list[VaultOverview] | None = None

    def close(self) -> None:
        """Shut down the internal event loop if initialized."""
        if self._runner is not None:
            self._runner.close()
            self._runner = None
        self._client = None
        self._vaults_cache = None

    def _run(self, coro: Coroutine[Any, Any, T]) -> T:
        if self._runner is None:
            self._runner = asyncio.Runner()
        try:
            return self._runner.run(coro)
        except OpError:
            raise
        except Exception as exc:
            raise OpError(str(exc)) from exc

    async def _get_client(self) -> Client:
        if self._client is not None:
            return self._client

        auth: str | DesktopAuth
        if self.account:
            auth = DesktopAuth(account_name=self.account)
        else:
            token = (
                self._service_account_token
                if self._service_account_token is not None
                else os.environ.get("OP_SERVICE_ACCOUNT_TOKEN")
            )
            if token:
                auth = token
            else:
                raise OpError(
                    "No 1Password credentials configured. Pass `--account <name>`, "
                    "set `ENVSYNC_ACCOUNT` or `account` in config.toml for Desktop "
                    "App auth, or set `OP_SERVICE_ACCOUNT_TOKEN`."
                )

        self._client = await Client.authenticate(
            auth=auth,
            integration_name="envsync",
            integration_version=_INTEGRATION_VERSION,
        )
        return self._client

    async def _get_vaults(self) -> list[VaultOverview]:
        if self._vaults_cache is None:
            client = await self._get_client()
            self._vaults_cache = await client.vaults.list()
        return self._vaults_cache

    async def _resolve_target_vaults(self) -> list[VaultOverview]:
        vaults = await self._get_vaults()
        if self.vault is None:
            return vaults
        matches = [v for v in vaults if v.id == self.vault or v.title == self.vault]
        if not matches:
            raise OpError(f"1Password vault {self.vault!r} not found.")
        return matches

    async def _resolve_create_vault_id(self) -> str:
        if self.vault is not None:
            return (await self._resolve_target_vaults())[0].id

        vaults = await self._get_vaults()
        for vault in vaults:
            if vault.vault_type == VaultType.PERSONAL:
                return vault.id
        if len(vaults) == 1:
            return vaults[0].id
        raise OpError(
            "Could not determine a default vault. Specify `--vault` or set `vault` "
            "in config.toml."
        )

    async def _list_documents_async(self) -> list[DocumentItem]:
        client = await self._get_client()
        vaults = await self._resolve_target_vaults()
        active_filter = ItemListFilterByState(
            content=ItemListFilterByStateInner(active=True, archived=False)
        )

        items: list[DocumentItem] = []
        for vault in vaults:
            overviews = await client.items.list(vault.id, active_filter)
            for overview in overviews:
                if overview.category != ItemCategory.DOCUMENT:
                    continue
                if self.tag not in overview.tags:
                    continue
                items.append(
                    DocumentItem(
                        id=overview.id,
                        title=overview.title,
                        vault_id=vault.id,
                        vault_name=vault.title,
                        updated_at=overview.updated_at.isoformat(),
                    )
                )
        return items

    def list_documents(self) -> list[DocumentItem]:
        """List active Document items tagged with `self.tag`."""
        return self._run(self._list_documents_async())

    async def _get_document_async(self, item_id: str, vault_id: str) -> bytes:
        client = await self._get_client()
        item = await client.items.get(vault_id, item_id)
        if item.document is None:
            raise OpError(f"Item {item_id!r} has no attached document.")
        return await client.items.files.read(vault_id, item_id, item.document)

    def get_document(self, item_id: str, vault_id: str) -> bytes:
        """Download raw document bytes from 1Password."""
        return self._run(self._get_document_async(item_id, vault_id))

    async def _create_document_async(
        self, title: str, file_name: str, content: bytes
    ) -> None:
        client = await self._get_client()
        vault_id = await self._resolve_create_vault_id()
        params = ItemCreateParams(
            category=ItemCategory.DOCUMENT,
            vault_id=vault_id,
            title=title,
            tags=[self.tag],
            document=DocumentCreateParams(name=file_name, content=content),
        )
        await client.items.create(params)

    def create_document(self, title: str, file_name: str, content: bytes) -> None:
        """Create a new Document item in 1Password."""
        self._run(self._create_document_async(title, file_name, content))

    async def _edit_document_async(
        self, item_id: str, vault_id: str, file_name: str, content: bytes
    ) -> None:
        client = await self._get_client()
        item = await client.items.get(vault_id, item_id)
        await client.items.files.replace_document(
            item,
            DocumentCreateParams(name=file_name, content=content),
        )

    def edit_document(
        self, item_id: str, vault_id: str, file_name: str, content: bytes
    ) -> None:
        """Replace the file content of an existing Document item."""
        self._run(self._edit_document_async(item_id, vault_id, file_name, content))

    async def _archive_document_async(self, item_id: str, vault_id: str) -> None:
        client = await self._get_client()
        await client.items.archive(vault_id, item_id)

    def archive_document(self, item_id: str, vault_id: str) -> None:
        """Archive a Document item in 1Password."""
        self._run(self._archive_document_async(item_id, vault_id))
