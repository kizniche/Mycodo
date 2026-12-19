"""Mycodo's place in InfluxDB: its bucket and the token that reaches only it."""

import os

import pytest

from mycodo.admin import influxdb
from mycodo.admin.system import AdminError


def test_an_influxdb_that_was_never_set_up_is_set_up(influx):
    assert influxdb.reachable(influx.url) and influxdb.never_set_up(influx.url)
    access = influxdb.first_setup(influx.url)
    assert (access.org, access.bucket) == ("mycodo", "mycodo")
    assert influx.tokens[access.operator_token]["operator"] and not influx.tokens[access.token].get("operator")
    assert not influxdb.never_set_up(influx.url)
    with pytest.raises(AdminError, match="InfluxDB refused to be set up: onboarding has already been completed"):
        influxdb.first_setup(influx.url)


def test_a_bucket_and_token_in_an_influxdb_that_is_set_up(influx):
    operator = influx.set_up_by_someone_else(bucket="theirs")
    # No bucket called mycodo yet: that's the name
    first = influxdb.access_with(influx.url, operator)
    assert first.bucket == "mycodo" and first.operator_token is None
    # Now there is one, and it could be anyone's: the other name, made once and used again
    second, third = influxdb.access_with(influx.url, operator), influxdb.access_with(influx.url, operator)
    assert second.bucket == third.bucket == "mycodo9" and second.token != third.token
    assert sorted(influx.buckets) == ["mycodo", "mycodo9", "theirs"]
    # An org that isn't there is made
    assert influxdb.access_with(influx.url, operator, org="greenhouse").org == "greenhouse"
    assert "greenhouse" in influx.orgs


def test_what_goes_wrong_is_said_without_the_token(influx):
    influx.set_up_by_someone_else()
    with pytest.raises(AdminError, match="InfluxDB refused listing its orgs: the token isn't allowed to") as error:
        influxdb.access_with(influx.url, "not-a-token-that-works")
    assert "not-a-token-that-works" not in str(error.value)
    with pytest.raises(AdminError, match="InfluxDB refused deleting the token made for the setup"):
        influxdb.delete_token(influx.url, influx.add_operator()[1], "00000000000000ff")
    assert not influxdb.reachable("http://127.0.0.1:9")
    with pytest.raises(AdminError, match="InfluxDB doesn't answer at http://127.0.0.1:9"):
        influxdb.never_set_up("http://127.0.0.1:9")


def test_the_recovery_commands_tables_are_read(influx):
    assert influxdb._rows("ID\t\t\tName\n11cfc3509782c000\tsomeone\n") == [["11cfc3509782c000", "someone"]]
    influx.add_operator()
    token_id, token = influx.add_operator("someone's Recovery Token")
    rows = influxdb._rows(influx.recovery_table())
    assert rows[-1][0] == token_id and [field for field in rows[-1] if influxdb._TOKEN.match(field)] == [token]
    # Log lines and the heading aren't rows
    assert len(rows) == 2


@pytest.mark.skipif(not os.environ.get("MYCODO_TEST_INFLUXDB_URL"), reason="No InfluxDB to test against was given")
def test_against_a_real_influxdb():
    import httpx

    url, operator = os.environ["MYCODO_TEST_INFLUXDB_URL"], os.environ["MYCODO_TEST_INFLUXDB_TOKEN"]
    assert influxdb.reachable(url) and not influxdb.never_set_up(url)
    access = influxdb.access_with(url, operator, org=os.environ["MYCODO_TEST_INFLUXDB_ORG"])
    assert access.bucket in ("mycodo", "mycodo9")
    headers = {"Authorization": f"Token {access.token}"}
    where = {"org": access.org, "bucket": access.bucket, "precision": "s"}
    # The token writes to Mycodo's bucket
    assert httpx.post(f"{url}/api/v2/write", params=where, headers=headers, content="check value=1").status_code == 204
    # And to no other, and it can't make tokens
    elsewhere = where | {"bucket": "_monitoring"}
    other = httpx.post(f"{url}/api/v2/write", params=elsewhere, headers=headers, content="check value=1")
    assert other.status_code in (403, 404)
    with pytest.raises(AdminError, match="refused"):
        influxdb.access_with(url, access.token, org=access.org)
    # Tidied up: the tokens this test made
    listed = httpx.get(f"{url}/api/v2/authorizations", headers={"Authorization": f"Token {operator}"}).json()
    for made in listed["authorizations"]:
        if made["description"] == "Mycodo 9: reads and writes its bucket":
            influxdb.delete_token(url, operator, made["id"])
