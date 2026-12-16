from pathlib import Path

import httpx

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.verify.email_verify import MockEmailVerifier, ZeroBounceClient
from solvexa_leadgen.verify.runner import verify_leads

FIXTURES = Path(__file__).parent / "fixtures"


def test_zerobounce_client_maps_provider_statuses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["api_key"] == "test-key"
        assert request.url.params["email"] == "person@example.com"
        return httpx.Response(
            200,
            json={
                "address": "person@example.com",
                "status": "valid",
                "sub_status": "",
            },
        )

    client = ZeroBounceClient(
        "test-key", httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = client.verify("Person@Example.com")

    assert result.email == "person@example.com"
    assert result.status == "valid"
    assert result.source == "zerobounce"


def test_mock_verifier_drops_invalid_catchall_and_disposable() -> None:
    verifier = MockEmailVerifier(FIXTURES / "email_verification.json")

    assert verifier.verify("maya@cedarhouserealty.com").status == "valid"
    assert verifier.verify("invalid@example.com").status == "invalid"
    assert verifier.verify("catchall@example.com").status == "risky"
    assert verifier.verify("disposable@example.com").status == "invalid"
    assert verifier.verify("not-in-fixtures@example.com").status == "risky"
    assert verifier.verify("").status == "invalid"


def test_verify_runner_persists_results_source_and_timestamp(tmp_path: Path) -> None:
    database_path = tmp_path / "verify.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        connection.executemany(
            "INSERT INTO leads (company, email) VALUES (?, ?)",
            [
                ("Valid Realty", "maya@cedarhouserealty.com"),
                ("Invalid Realty", "invalid@example.com"),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    count = verify_leads(
        MockEmailVerifier(FIXTURES / "email_verification.json"), database_path
    )

    assert count == 2
    connection = get_connection(database_path)
    try:
        results = connection.execute(
            """
            SELECT email, email_status, verification_source, verified_at
            FROM leads ORDER BY email
            """
        ).fetchall()
    finally:
        connection.close()
    assert [(row["email"], row["email_status"]) for row in results] == [
        ("invalid@example.com", "invalid"),
        ("maya@cedarhouserealty.com", "valid"),
    ]
    assert all(row["verification_source"] == "mock" for row in results)
    assert all(row["verified_at"] for row in results)
