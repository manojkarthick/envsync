from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from onepassword import (
    DesktopAuth,
    DocumentCreateParams,
    FileAttributes,
    ItemCategory,
    ItemCreateParams,
    VaultType,
)

from envsync.op import OpClient, OpError


def _make_vault(
    vault_id: str, title: str, vault_type: VaultType = VaultType.PERSONAL
) -> SimpleNamespace:
    return SimpleNamespace(id=vault_id, title=title, vault_type=vault_type)


def _make_overview(
    item_id: str,
    title: str,
    vault_id: str,
    *,
    category: ItemCategory = ItemCategory.DOCUMENT,
    tags: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=item_id,
        title=title,
        vault_id=vault_id,
        category=category,
        tags=tags if tags is not None else ["envsync"],
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _mock_sdk(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, SimpleNamespace]:
    fake_client = SimpleNamespace(
        vaults=SimpleNamespace(list=AsyncMock()),
        items=SimpleNamespace(
            list=AsyncMock(),
            get=AsyncMock(),
            create=AsyncMock(),
            archive=AsyncMock(),
            files=SimpleNamespace(
                read=AsyncMock(),
                replace_document=AsyncMock(),
            ),
        ),
    )
    auth_mock = AsyncMock(return_value=fake_client)
    monkeypatch.setattr("envsync.op.Client.authenticate", auth_mock)
    return auth_mock, fake_client


def test_authenticate_uses_desktop_auth_when_account_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_mock, fake_client = _mock_sdk(monkeypatch)
    fake_client.vaults.list.return_value = [_make_vault("v1", "Private")]
    fake_client.items.list.return_value = []

    client = OpClient(account="Personal")
    try:
        assert client.list_documents() == []
    finally:
        client.close()

    auth_mock.assert_awaited_once()
    auth_arg = auth_mock.call_args.kwargs["auth"]
    assert isinstance(auth_arg, DesktopAuth)
    assert auth_arg.account_name == "Personal"


def test_authenticate_falls_back_to_service_account_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_mock, fake_client = _mock_sdk(monkeypatch)
    monkeypatch.setenv("OP_SERVICE_ACCOUNT_TOKEN", "ops_test_token")
    fake_client.vaults.list.return_value = [_make_vault("v1", "Private")]
    fake_client.items.list.return_value = []

    client = OpClient()
    try:
        assert client.list_documents() == []
    finally:
        client.close()

    assert auth_mock.call_args.kwargs["auth"] == "ops_test_token"


def test_authenticate_errors_when_no_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OP_SERVICE_ACCOUNT_TOKEN", raising=False)
    client = OpClient()
    try:
        with pytest.raises(OpError, match="No 1Password credentials configured"):
            client.list_documents()
    finally:
        client.close()


def test_list_documents_filters_by_category_tag_and_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, fake_client = _mock_sdk(monkeypatch)
    fake_client.vaults.list.return_value = [
        _make_vault("v1", "Private"),
        _make_vault("v2", "Work", VaultType.USERCREATED),
    ]
    fake_client.items.list.return_value = [
        _make_overview("id-1", "acme/webapp:.envrc", "v1", tags=["envsync"]),
        _make_overview("id-2", "acme/webapp:.env", "v1", tags=["other"]),
        _make_overview(
            "id-3",
            "acme/webapp:login",
            "v1",
            category=ItemCategory.LOGIN,
            tags=["envsync"],
        ),
    ]

    client = OpClient(account="Personal", vault="Private", tag="envsync")
    try:
        docs = client.list_documents()
    finally:
        client.close()

    assert len(docs) == 1
    assert docs[0].id == "id-1"
    assert docs[0].vault_id == "v1"
    assert docs[0].vault_name == "Private"
    assert docs[0].split_title() == ("acme/webapp", ".envrc")
    fake_client.items.list.assert_awaited_once()
    assert fake_client.items.list.call_args.args[0] == "v1"


def test_get_document_reads_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    _, fake_client = _mock_sdk(monkeypatch)
    attrs = FileAttributes(name=".envrc", id="file-1", size=12)
    fake_client.items.get.return_value = SimpleNamespace(document=attrs)
    fake_client.items.files.read.return_value = b"export A=1\n"

    client = OpClient(account="Personal")
    try:
        data = client.get_document("item-1", "v1")
    finally:
        client.close()

    assert data == b"export A=1\n"
    fake_client.items.files.read.assert_awaited_once_with("v1", "item-1", attrs)


def test_create_document_uses_personal_vault_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, fake_client = _mock_sdk(monkeypatch)
    fake_client.vaults.list.return_value = [
        _make_vault("v-shared", "Shared", VaultType.USERCREATED),
        _make_vault("v-personal", "Private", VaultType.PERSONAL),
    ]

    client = OpClient(account="Personal", tag="envsync")
    try:
        client.create_document("acme/webapp:.env", ".env", b"SECRET=1\n")
    finally:
        client.close()

    fake_client.items.create.assert_awaited_once()
    params = fake_client.items.create.call_args.args[0]
    assert isinstance(params, ItemCreateParams)
    assert params.vault_id == "v-personal"
    assert params.category == ItemCategory.DOCUMENT
    assert params.title == "acme/webapp:.env"
    assert params.tags == ["envsync"]
    assert params.document == DocumentCreateParams(name=".env", content=b"SECRET=1\n")


def test_edit_and_archive_document(monkeypatch: pytest.MonkeyPatch) -> None:
    _, fake_client = _mock_sdk(monkeypatch)
    existing_item = SimpleNamespace(id="item-1", vault_id="v1")
    fake_client.items.get.return_value = existing_item

    client = OpClient(account="Personal")
    try:
        client.edit_document("item-1", "v1", ".env", b"NEW=2\n")
        client.archive_document("item-1", "v1")
    finally:
        client.close()

    fake_client.items.files.replace_document.assert_awaited_once_with(
        existing_item,
        DocumentCreateParams(name=".env", content=b"NEW=2\n"),
    )
    fake_client.items.archive.assert_awaited_once_with("v1", "item-1")
