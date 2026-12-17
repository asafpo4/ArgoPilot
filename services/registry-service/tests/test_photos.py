"""Plot photos against moto: a fake S3 inside the test process. No AWS account, no network.

When things happen, and why the order matters:
- Settings (AWS_S3_BUCKET, AWS_REGION) are read once, at app startup: main.lifespan calls
  config.load_settings() when the `client` fixture enters TestClient(app). So the variables must
  be set before `client` starts.
- The boto3 client is made per request: photos.s3_client() calls boto3.client() inside the
  endpoint. Credentials are looked up when that client signs its first request. So the fake
  credentials, the empty AWS config files and mock_aws() must all be in place before any request.
- The `s3` fixture (with `fake_aws_env`) does all of this, and the `client` fixture below is overridden to depend on
  `s3`, so `s3` always runs first, whatever order a test lists its arguments in.

The real bucket cannot be reached, also on a laptop with ~/.aws/credentials: the credentials are
fake, AWS_SHARED_CREDENTIALS_FILE and AWS_CONFIG_FILE point at a file that does not exist, any
profile or endpoint override is removed, and pytest-socket (pyproject addopts) blocks every
non-local connection, so a call that escaped moto would fail, not reach AWS.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
import botocore.session
from botocore.config import Config
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, HTTPClientError, NoCredentialsError
from fastapi.testclient import TestClient
from moto import mock_aws
from pytest_socket import SocketConnectBlockedError

import photos
from problems import assert_problem

NORTH_BLOCK = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"
DEMO_COOPERATIVE = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"
UNKNOWN_PLOT = "00000000-0000-0000-0000-000000000000"
NORTH_KEY = f"{DEMO_COOPERATIVE}/{NORTH_BLOCK}/photo"
BUCKET = "test-agropilot-photos"
# Not boto3's default region, and not AWS_DEFAULT_REGION below: proves the app passes its setting.
REGION = "eu-west-1"

JPEG = b"\xff\xd8\xff\xe0 fake jpeg bytes"
PNG = b"\x89PNG fake png bytes"

ACCESS_DENIED = ClientError({"Error": {"Code": "AccessDenied", "Message": "Access Denied"}}, "PutObject")
S3_DOWN = EndpointConnectionError(endpoint_url=f"https://{BUCKET}.s3.{REGION}.amazonaws.com/")

# Variables that could point boto3 at a real account or a real endpoint.
AWS_OVERRIDES = (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_S3",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
)


@dataclass
class FakeS3:
    """The moto bucket, plus what the app's own S3 clients did.

    `calls` records every S3 operation the app's clients make (operation, bucket, key).
    Set `error` to make the app's next S3 calls raise it, as a real boto3 client would.
    """

    admin: Any  # a client of the test's own, to look into the fake bucket
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)
    error: Exception | None = None

    def objects(self) -> dict[str, tuple[bytes, str]]:
        """Every object in the fake bucket: key -> (bytes, content type)."""
        listing = self.admin.list_objects_v2(Bucket=BUCKET).get("Contents", [])
        result = {}
        for item in listing:
            obj = self.admin.get_object(Bucket=BUCKET, Key=item["Key"])
            result[item["Key"]] = (obj["Body"].read(), obj["ContentType"])
        return result


@pytest.fixture
def fake_aws_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Fake credentials and no AWS config files: boto3 cannot find the developer's real account."""
    for name in AWS_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    missing = tmp_path / "no-aws-config"  # never created
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(missing))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(missing))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def s3(fake_aws_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeS3]:
    # The app's settings. Read at startup, so set before the `client` fixture starts the app.
    monkeypatch.setenv("AWS_S3_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)

    with mock_aws():
        admin = boto3.client("s3", region_name=REGION)
        admin.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        fake = FakeS3(admin=admin)
        real_client = boto3.client

        def recording_client(*args: Any, **kwargs: Any) -> Any:
            app_client = real_client(*args, **kwargs)
            fake.regions.append(app_client.meta.region_name)

            # provide-client-params: every operation, with its API parameters, before it is sent.
            def before_call(model: Any, params: dict[str, Any], **_: Any) -> None:
                fake.calls.append((model.name, params.get("Bucket", ""), params.get("Key", "")))
                if fake.error is not None:
                    raise fake.error

            app_client.meta.events.register("provide-client-params.s3.*", before_call)
            return app_client

        # photos.s3_client calls boto3.client; this wraps the real one, so moto still answers.
        monkeypatch.setattr(photos.boto3, "client", recording_client)
        yield fake


@pytest.fixture
def client(s3: FakeS3, client: TestClient) -> TestClient:
    """The conftest client, started only after `s3` has set the environment and moto."""
    return client


def upload(client: TestClient, plot_id: str, data: bytes, content_type: str) -> Any:
    return client.post(f"/v1/plots/{plot_id}/photo", files={"file": ("north.jpg", data, content_type)})


@pytest.mark.filterwarnings("ignore:A test tried to use socket:UserWarning")
def test_the_real_aws_cannot_be_reached(fake_aws_env: None) -> None:
    """Without moto: boto3 sees only the fake keys, and a real request never leaves the machine.

    pytest-socket blocks the connect (HTTPClientError). Where DNS does not work either, the
    request stops one step earlier (EndpointConnectionError). Both mean AWS was not reached.
    """
    session = botocore.session.get_session()
    assert session.get_credentials().access_key == "testing"
    assert not Path(session.get_config_variable("credentials_file")).exists()
    assert not Path(session.get_config_variable("config_file")).exists()
    real = session.create_client("s3", region_name=REGION, config=Config(retries={"max_attempts": 1}))
    with pytest.raises((HTTPClientError, EndpointConnectionError)) as raised:
        real.list_objects_v2(Bucket=BUCKET)
    if isinstance(raised.value, HTTPClientError):
        assert isinstance(raised.value.kwargs["error"], SocketConnectBlockedError)


def test_upload_returns_201_with_key_and_stores_the_bytes_in_s3(s3: FakeS3, client: TestClient) -> None:
    response = upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    assert response.status_code == 201
    assert response.json() == {"plot_id": NORTH_BLOCK, "key": NORTH_KEY, "content_type": "image/jpeg"}
    assert s3.objects() == {NORTH_KEY: (JPEG, "image/jpeg")}
    assert s3.calls == [("PutObject", BUCKET, NORTH_KEY)]
    assert s3.regions == [REGION]


def test_download_returns_the_uploaded_bytes_with_their_content_type(s3: FakeS3, client: TestClient) -> None:
    upload(client, NORTH_BLOCK, PNG, "image/png")

    response = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")

    assert response.status_code == 200
    assert response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert s3.calls[-1] == ("GetObject", BUCKET, NORTH_KEY)


def test_download_reads_the_bytes_from_s3_not_from_the_database(s3: FakeS3, client: TestClient) -> None:
    upload(client, NORTH_BLOCK, PNG, "image/png")
    s3.admin.put_object(Bucket=BUCKET, Key=NORTH_KEY, Body=b"changed in S3", ContentType="image/png")

    assert client.get(f"/v1/plots/{NORTH_BLOCK}/photo").content == b"changed in S3"


def test_second_upload_overwrites_the_first(s3: FakeS3, client: TestClient) -> None:
    upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    response = upload(client, NORTH_BLOCK, PNG, "image/png")

    assert response.status_code == 201
    assert response.json()["key"] == NORTH_KEY
    assert client.get(f"/v1/plots/{NORTH_BLOCK}/photo").content == PNG
    assert s3.objects() == {NORTH_KEY: (PNG, "image/png")}


def test_upload_does_not_add_photo_fields_to_the_plot_json(s3: FakeS3, client: TestClient) -> None:
    before = client.get(f"/v1/plots/{NORTH_BLOCK}").json()

    upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    assert client.get(f"/v1/plots/{NORTH_BLOCK}").json() == before


@pytest.mark.parametrize("plot_id", [UNKNOWN_PLOT, "bad%00id"])
def test_upload_to_unknown_plot_returns_404_without_calling_s3(
    s3: FakeS3, client: TestClient, plot_id: str
) -> None:
    response = upload(client, plot_id, JPEG, "image/jpeg")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "NOT_FOUND"
    assert s3.calls == []
    assert s3.objects() == {}


@pytest.mark.parametrize(
    ("data", "content_type"),
    [
        (b"", "image/jpeg"),
        (JPEG, "image/gif"),
        (JPEG, "text/plain"),
        (b"x" * (photos.MAX_PHOTO_BYTES + 1), "image/jpeg"),
    ],
    ids=["empty", "gif", "text", "over-5-mb"],
)
def test_invalid_file_returns_422_without_calling_s3(
    s3: FakeS3, client: TestClient, data: bytes, content_type: str
) -> None:
    response = upload(client, NORTH_BLOCK, data, content_type)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "VALIDATION"
    assert s3.calls == []
    assert s3.objects() == {}


def test_file_of_exactly_5_mb_is_accepted(s3: FakeS3, client: TestClient) -> None:
    data = b"x" * photos.MAX_PHOTO_BYTES
    response = upload(client, NORTH_BLOCK, data, "image/webp")

    assert response.status_code == 201
    assert response.json() == {"plot_id": NORTH_BLOCK, "key": NORTH_KEY, "content_type": "image/webp"}
    assert s3.objects() == {NORTH_KEY: (data, "image/webp")}
    download = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")
    assert download.content == data
    assert download.headers["content-type"] == "image/webp"


def test_missing_file_field_returns_422(s3: FakeS3, client: TestClient) -> None:
    response = client.post(f"/v1/plots/{NORTH_BLOCK}/photo", data={"other": "value"})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION"
    assert s3.objects() == {}


@pytest.mark.parametrize(
    "error",
    [ACCESS_DENIED, NoCredentialsError(), S3_DOWN],
    ids=["client-error", "no-credentials", "s3-down"],
)
def test_s3_error_on_upload_returns_503_and_keeps_the_stored_photo(
    s3: FakeS3, client: TestClient, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    upload(client, NORTH_BLOCK, PNG, "image/png")
    s3.error = error

    response = upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    assert_problem(response, 503, "UNAVAILABLE", "Photo storage unavailable")
    assert response.headers["Retry-After"] == "5"
    assert type(error).__name__ in caplog.text
    assert s3.objects() == {NORTH_KEY: (PNG, "image/png")}
    s3.error = None
    stored = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")
    assert stored.content == PNG
    assert stored.headers["content-type"] == "image/png"


@pytest.mark.parametrize("error", [NoCredentialsError(), S3_DOWN], ids=["no-credentials", "s3-down"])
def test_s3_error_on_download_returns_503(
    s3: FakeS3, client: TestClient, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    upload(client, NORTH_BLOCK, JPEG, "image/jpeg")
    s3.error = error

    response = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")

    assert_problem(response, 503, "UNAVAILABLE", "Photo storage unavailable")
    assert response.headers["Retry-After"] == "5"
    assert type(error).__name__ in caplog.text


def test_missing_bucket_returns_503(
    s3: FakeS3, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """A real moto error, not an injected one: the bucket in the settings does not exist."""
    s3.admin.delete_bucket(Bucket=BUCKET)

    response = upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    assert_problem(response, 503, "UNAVAILABLE", "Photo storage unavailable")
    assert response.headers["Retry-After"] == "5"
    assert "NoSuchBucket" in caplog.text


def test_object_missing_in_s3_returns_503(
    s3: FakeS3, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """The database still has the key, but the object is gone from the bucket (moto's NoSuchKey)."""
    upload(client, NORTH_BLOCK, JPEG, "image/jpeg")
    s3.admin.delete_object(Bucket=BUCKET, Key=NORTH_KEY)

    response = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")

    assert_problem(response, 503, "UNAVAILABLE", "Photo storage unavailable")
    assert response.headers["Retry-After"] == "5"
    assert "NoSuchKey" in caplog.text


@pytest.mark.parametrize("plot_id", [UNKNOWN_PLOT, "bad%00id"])
def test_download_for_unknown_plot_returns_404(s3: FakeS3, client: TestClient, plot_id: str) -> None:
    response = client.get(f"/v1/plots/{plot_id}/photo")

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    assert s3.calls == []


def test_download_for_plot_without_photo_returns_404(s3: FakeS3, client: TestClient) -> None:
    response = client.get(f"/v1/plots/{NORTH_BLOCK}/photo")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "NOT_FOUND"
    assert s3.calls == []


def test_deleting_a_plot_with_a_photo_still_works(s3: FakeS3, client: TestClient) -> None:
    upload(client, NORTH_BLOCK, JPEG, "image/jpeg")

    deleted = client.delete(f"/v1/plots/{NORTH_BLOCK}")

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert_problem(client.get(f"/v1/plots/{NORTH_BLOCK}"), 404, "NOT_FOUND", "Plot not found")
    assert_problem(client.get(f"/v1/plots/{NORTH_BLOCK}/photo"), 404, "NOT_FOUND", "Plot not found")
