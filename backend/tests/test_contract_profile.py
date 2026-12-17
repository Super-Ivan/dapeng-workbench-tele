import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import existing_contracts as contracts


def test_custom_prefixes(monkeypatch):
    monkeypatch.setenv("CONTRACT_ORG_PREFIXES", '["云市","云市新区","云市"]')
    settings = Settings(_env_file=None)
    assert settings.contract_org_prefixes == ("云市新区", "云市")
    monkeypatch.setattr(contracts, "_ORG_PREFIXES", settings.contract_org_prefixes)
    assert contracts.normalize_customer_name("云市新区 交通局") == "交通局"
    assert contracts.normalize_customer_name("云市") == "云市"
    assert contracts.normalize_customer_name("星海市交通局") == "星海市交通局"


def test_empty_list_and_invalid_prefix(monkeypatch):
    monkeypatch.setenv("CONTRACT_ORG_PREFIXES", "[]")
    assert Settings(_env_file=None).contract_org_prefixes == ()
    for value in ('[""]', '[" "]', '["a/b"]'):
        monkeypatch.setenv("CONTRACT_ORG_PREFIXES", value)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)
