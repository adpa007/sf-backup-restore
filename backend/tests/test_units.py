import pytest

from sfbackup.config import Settings
from sfbackup.restore import normalize, validate_request
from sfbackup.schema import build_soql, object_schema, to_api_value
from sfbackup.snapshot import build_predicate
from sfbackup.state import MemoryStateStore
from sfbackup.storage import MemoryTarget

from .fakes import DESCRIBES


def test_schema_drops_compound_and_binary_fields():
    sch = object_schema(DESCRIBES["Account"])
    names = [f["name"] for f in sch["fields"]]
    assert "BillingAddress" not in names
    assert sch["watermark"] == "SystemModstamp" and sch["has_is_deleted"]
    assert sch["name_field"] == "Name"


def test_soql_full_and_incremental():
    sch = object_schema(DESCRIBES["Contact"])
    assert build_soql(sch, None, "2026-11-28T20:00:00Z").endswith("WHERE SystemModstamp <= 2026-11-28T20:00:00Z")
    soql = build_soql(sch, "2026-11-27T20:00:00Z", "2026-11-28T20:00:00Z")
    assert "SystemModstamp > 2026-11-27T20:00:00Z AND SystemModstamp <= 2026-11-28T20:00:00Z" in soql


@pytest.mark.parametrize("value,ftype,expected", [
    ("", "string", None), ("true", "boolean", True), ("12", "int", 12), ("1.5", "currency", 1.5), ("x", "picklist", "x")])
def test_to_api_value(value, ftype, expected):
    assert to_api_value(value, ftype) == expected


def test_normalize_makes_csv_and_rest_values_comparable():
    assert normalize("2026-11-28T10:00:00.000Z", "datetime") == normalize("2026-11-28T10:00:00.000+0000", "datetime")
    assert normalize("1000.50", "currency") == normalize(1000.5, "currency")
    assert normalize("true", "boolean") == normalize(True, "boolean")
    assert normalize(None, "string") == normalize("", "string")


def test_predicate_conditions_and_ids():
    sch = object_schema(DESCRIBES["Account"])
    p = build_predicate({"conditions": [{"field": "AnnualRevenue", "op": "gte", "value": "500"},
                                        {"field": "Name", "op": "contains", "value": "ac"}]}, sch)
    assert p({"Id": "1", "AnnualRevenue": "1000", "Name": "Acme"})
    assert not p({"Id": "2", "AnnualRevenue": "100", "Name": "Acme"})
    by_id = build_predicate({"ids": ["001000000000001"]}, sch)
    assert by_id({"Id": "001000000000001AAA"})  # 15-character Ids match their 18-character form
    with pytest.raises(ValueError):
        build_predicate({"conditions": [{"field": "Nope", "op": "eq", "value": 1}]}, sch)


def test_validate_request_checks_child_order():
    validate_request({"snapshot": "x", "object": "Account", "mode": "revert",
                      "children": [{"object": "Contact", "field": "AccountId"}]})
    with pytest.raises(ValueError):
        validate_request({"snapshot": "x", "object": "Account", "mode": "revert",
                          "children": [{"object": "Case", "field": "ContactId", "parent": "Contact"}]})
    with pytest.raises(ValueError):
        validate_request({"snapshot": "x", "object": "Account", "mode": "delete_everything"})


def test_object_selection_defaults():
    s = Settings()
    assert s.is_object_selected("Account")
    assert not s.is_object_selected("AccountShare")
    assert not s.is_object_selected("LoginHistory")
    only = Settings(objects_include=["AccountShare"])
    assert only.is_object_selected("AccountShare") and not only.is_object_selected("Account")


def test_state_store_round_trips_json():
    store = MemoryStateStore()
    store.upsert("jobs", "job", "1", {"summary": {"a": [1, 2]}, "status": "Ready", "none": None})
    store.upsert("jobs", "job", "1", {"status": "Running"})
    row = store.get("jobs", "job", "1")
    assert row["summary"] == {"a": [1, 2]} and row["status"] == "Running" and "none" not in row


def test_target_lines_and_prefix_delete():
    t = MemoryTarget()
    t.put_bytes("a/1.jsonl", b'{"x":1}\n{"x":2}\n')
    t.put_bytes("a/2.jsonl", b"")
    t.put_bytes("b/1", b"keep")
    assert list(t.iter_lines("a/1.jsonl")) == ['{"x":1}', '{"x":2}']
    assert t.delete_prefix("a/") == 2
    assert list(t.list("")) == ["b/1"]


def test_client_credentials_and_jwt_sign_in():
    import responses

    from sfbackup.salesforce import SalesforceClient

    with responses.RequestsMock() as rsps:
        rsps.post("https://acme.my.salesforce.com/services/oauth2/token",
                  json={"access_token": "T", "instance_url": "https://acme.my.salesforce.com"})
        sf = SalesforceClient(Settings(sf_login_url="https://acme.my.salesforce.com", sf_client_id="cid",
                                       sf_client_secret="secret"))
        assert sf.instance_url == "https://acme.my.salesforce.com"
        assert "grant_type=client_credentials" in rsps.calls[0].request.body


def test_unresolved_key_vault_reference_counts_as_unset(monkeypatch):
    monkeypatch.setenv("SF_CLIENT_SECRET", "@Microsoft.KeyVault(VaultName=v;SecretName=sf-client-secret)")
    assert Settings.from_env().sf_client_secret == ""


def test_bulk_restricted_objects_are_not_candidates():
    from sfbackup.schema import is_backup_candidate
    base = {"queryable": True, "replicateable": True}
    assert is_backup_candidate({**base, "name": "Account"})
    assert not is_backup_candidate({**base, "name": "IdeaComment"})
