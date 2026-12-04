import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

# Ensure paths
root_dir = Path(__file__).resolve().parent.parent / "meroshare-bot-master"
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from bot.api_client import MeroshareAPIClient
from bot.models import MeroshareNetworkError


def test_api_client_get_capitals():
    client = MeroshareAPIClient()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = [
        {"id": 130, "code": "13010100", "name": "Global IME Capital Ltd."}
    ]

    with patch.object(client.session, "get", return_value=mock_response):
        capitals = client.get_capitals()
        assert len(capitals) == 1
        assert capitals[0]["id"] == 130
        assert capitals[0]["name"] == "Global IME Capital Ltd."


def test_api_client_login_success():
    client = MeroshareAPIClient()
    mock_capitals = [{"id": 130, "code": "13010100", "name": "Global IME Capital Ltd."}]
    
    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 200
    mock_post_resp.headers = {"Authorization": "Bearer mock-auth-token-12345"}
    mock_post_resp.content = b""

    with patch.object(client, "get_capitals", return_value=mock_capitals), \
         patch.object(client, "_request_with_retry", return_value=mock_post_resp):
        ok, msg, token = client.login("13010100", "12345678", "Password123")
        assert ok is True
        assert "successful" in msg.lower()
        assert token == "Bearer mock-auth-token-12345"


def test_api_client_login_invalid_credentials():
    client = MeroshareAPIClient()
    mock_capitals = [{"id": 130, "code": "13010100", "name": "Global IME Capital Ltd."}]

    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 401
    mock_post_resp.text = '{"message": "Invalid username or password"}'

    with patch.object(client, "get_capitals", return_value=mock_capitals), \
         patch.object(client, "_request_with_retry", return_value=mock_post_resp):
        ok, msg, token = client.login("13010100", "12345678", "WrongPass")
        assert ok is False
        assert "invalid" in msg.lower()
        assert token is None


def test_api_client_login_empty_capital_id():
    client = MeroshareAPIClient()
    ok, msg, token = client.login("", "12345678", "Password123")
    assert ok is False
    assert "empty or missing" in msg
    assert token is None

    ok_ws, msg_ws, _token_ws = client.login("   ", "12345678", "Password123")
    assert ok_ws is False
    assert "empty or missing" in msg_ws


def test_api_client_request_retry_on_timeout():
    """Verify exponential backoff retry on transient RequestException and eventual MeroshareNetworkError."""
    client = MeroshareAPIClient(timeout=1, max_retries=2)

    with patch.object(client.session, "get", side_effect=requests.exceptions.Timeout("Connection timed out")):
        with pytest.raises(MeroshareNetworkError) as exc_info:
            client._request_with_retry("GET", "https://backend.cdsc.com.np/api/dummy")
        assert isinstance(exc_info.value, MeroshareNetworkError)
        assert "failed after 2 attempts" in str(exc_info.value).lower()
        assert client.session.get.call_count == 2


def test_api_client_get_applicable_issues():
    client = MeroshareAPIClient()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = '{"object": []}'
    mock_response.json.return_value = {
        "object": [
            {
                "companyShareId": 101,
                "companyName": "Upper Tamakoshi Hydropower",
                "scrip": "UPPER",
                "shareTypeName": "IPO",
                "minUnit": "10",
                "maxUnit": "1000",
            }
        ]
    }

    with patch.object(client, "_request_with_retry", return_value=mock_response):
        issues = client.get_applicable_issues("Bearer test-token")
        assert len(issues) == 1
        assert issues[0]["companyName"] == "Upper Tamakoshi Hydropower"
        assert issues[0]["companyShareId"] == 101


def test_api_client_check_application_status():
    client = MeroshareAPIClient()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = '{"object": []}'
    mock_response.json.return_value = {
        "statusName": "APPLIED",
        "appliedKitta": 10,
        "message": "Already applied for this issue",
    }

    with patch.object(client, "_request_with_retry", return_value=mock_response):
        status = client.check_application_status("Bearer test-token", 101)
        assert status is not None
        assert status.get("statusName") == "APPLIED"


def test_api_client_apply_ipo_success():
    client = MeroshareAPIClient()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = '{"message": "Share applied successfully", "status": "SUCCESS"}'
    mock_response.json.return_value = {
        "message": "Share applied successfully",
        "status": "SUCCESS",
    }

    user_details = {
        "demat": "1301010012345678",
        "boid": "1301010012345678",
        "name": "Hari Sharma",
    }
    bank_info = {
        "bankCode": "01",
        "accountBranchId": "001",
        "accountNumber": "0010010001",
        "id": "12345",
    }

    with patch.object(client, "_request_with_retry", return_value=mock_response):
        ok, msg = client.apply_ipo(
            token="Bearer test-token",
            user_details=user_details,
            bank_info=bank_info,
            company_share_id=101,
            kitta=10,
            crn="CRN123456",
            txn_pin="1234",
        )
        assert ok is True
        assert "successfully" in msg.lower()


def test_api_client_apply_ipo_official_schema_and_url():
    """Verify apply_ipo calls /meroShare/applicantForm/share/apply with CreateApplicantModel keys."""
    client = MeroshareAPIClient()
    mock_response = MagicMock()
    mock_response.status_code = 201
    mock_response.text = '{"message": "Share has been applied successfully."}'
    mock_response.json.return_value = {"message": "Share has been applied successfully."}

    user_details = {"demat": "1301650000540294", "boid": "00540294", "id": 1594320}
    bank_info = {
        "bankId": 13,
        "id": 13,
        "accountNumber": "04801900867066000001",
        "accountBranchId": 1062,
        "accountTypeId": 1,
        "customerId": 1948928,
    }

    with patch.object(client, "_request_with_retry", return_value=mock_response) as mock_req:
        ok, msg = client.apply_ipo(
            token="tok",
            user_details=user_details,
            bank_info=bank_info,
            company_share_id=807,
            kitta=10,
            crn="867066",
            txn_pin="1234",
        )
        assert ok is True
        assert "applied successfully" in msg.lower()
        _, kwargs = mock_req.call_args
        assert mock_req.call_args[0][1].endswith("/meroShare/applicantForm/share/apply")
        payload = kwargs["json_payload"]
        assert payload["bankId"] == 13
        assert payload["customerId"] == 1948928
        assert payload["accountBranchId"] == 1062
        assert payload["accountTypeId"] == 1
        assert payload["accountNumber"] == "04801900867066000001"
        assert payload["transactionPIN"] == "1234"
        assert payload["crnNumber"] == "867066"
        assert payload["companyShareId"] == 807


def test_api_client_get_applicable_issues_waf_browser_fallback():
    """Verify F5 WAF HTML rejection triggers seamless browser fetch fallback."""
    client = MeroshareAPIClient()
    waf_resp = MagicMock()
    waf_resp.status_code = 200
    waf_resp.headers = {"content-type": "text/html"}
    waf_resp.text = "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>"

    fallback_json = '{"object": [{"companyShareId": 807, "companyName": "Him Parbat Hydropower Limited", "scrip": "HPHL"}]}'

    with patch.object(client, "_request_with_retry", return_value=waf_resp), \
         patch.object(client, "_browser_fetch", return_value=(200, fallback_json)) as mock_bf:
        issues = client.get_applicable_issues("tok")
        mock_bf.assert_called_once()
        assert len(issues) == 1
        assert issues[0]["companyShareId"] == 807
        assert issues[0]["scrip"] == "HPHL"


def test_api_client_get_applicable_issues_waf_fallback_error_surfaces():
    """Ensure browser fetch failures raise MeroshareNetworkError instead of returning empty issues."""
    client = MeroshareAPIClient()
    waf_resp = MagicMock()
    waf_resp.status_code = 200
    waf_resp.headers = {"content-type": "text/html"}
    waf_resp.text = "<html><head><title>Request Rejected</title></head></html>"

    with patch.object(client, "_request_with_retry", return_value=waf_resp), \
         patch.object(client, "_browser_fetch", side_effect=NotImplementedError()):
        with pytest.raises(MeroshareNetworkError) as exc_info:
            client.get_applicable_issues("tok")
        assert "NotImplementedError" in str(exc_info.value)
