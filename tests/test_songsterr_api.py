"""Offline regression tests for Songsterr rate limits."""

from unittest.mock import call, patch

import pytest
import requests

import sync


def response(status, retry_after=None):
    result = requests.Response()
    result.status_code = status
    result._content = b'{"songId": 1}'
    if retry_after is not None:
        result.headers["Retry-After"] = retry_after
    return result


@patch("utils.time.sleep")
@patch("utils.requests.get")
def test_metadata_retries_same_url_after_rate_limit(get, sleep):
    get.side_effect = [response(429, "5"), response(200)]
    assert sync.fetch_song_meta(1) == {"songId": 1}
    sleep.assert_called_once_with(5)
    assert get.call_count == 2
    assert get.call_args_list[0] == get.call_args_list[1]


@patch("utils.time.sleep")
@patch("utils.requests.get")
def test_video_points_respect_http_date(get, sleep):
    success = response(200)
    success._content = b"[]"
    get.side_effect = [response(429, "Thu, 01 Jan 1970 00:00:10 GMT"), success]
    with patch("utils.time.time", return_value=3.5):
        assert sync.fetch_video_points(1, 2) == []
    sleep.assert_called_once_with(7)


@patch("utils.time.sleep")
@patch("utils.requests.get")
def test_persistent_limit_uses_bounded_backoff(get, sleep):
    get.side_effect = [response(429), response(429, "invalid"), response(429)]
    with pytest.raises(requests.HTTPError, match="429") as error:
        sync.fetch_song_meta(1)
    assert error.value.response.status_code == 429
    assert sleep.call_args_list == [call(2), call(4)]
    assert get.call_count == 3


@pytest.mark.parametrize("status, message", [(429, "120 seconds"), (404, "404")])
@patch("utils.time.sleep")
@patch("utils.requests.get")
def test_long_wait_or_other_error_stops_immediately(get, sleep, status, message):
    get.return_value = response(status, "120")
    with pytest.raises(requests.HTTPError, match=message):
        sync.fetch_song_meta(1)
    sleep.assert_not_called()
    assert get.call_count == 1


@pytest.mark.parametrize("status, body", [
    (429, b'{"error":"challenge_required"}'),
    (403, b'{"code":"ERR_ACCESS_POLICY"}'),
])
def test_access_denial_does_not_retry(status, body):
    denied = response(status)
    denied._content = body
    with patch("utils.requests.get", return_value=denied) as get, patch("utils.time.sleep") as sleep:
        with pytest.raises(requests.HTTPError, match="declined automated access"):
            sync.fetch_song_meta(1)
        sleep.assert_not_called()
        assert get.call_count == 1
