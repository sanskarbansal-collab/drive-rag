import asyncio

import httpx
import pytest

from app.config import Settings
from app.connectors.google_drive import DriveError, GoogleDriveConnector, load_credentials
from app.models import Filters
from tests.conftest import SAMPLE

OPEN = Filters(include_archived=True, include_restricted=True)


def texts(service, query, f=OPEN):
    return " ".join(c.text for c, _ in service.store.keyword_search(query, 20, f))


async def test_first_sync_indexes_good_files_and_reports_bad_ones(service, drive):
    r = await service.sync.run()
    assert len(r.added) == 12 and r.unchanged == 0
    assert {f["file"].split("/")[-1]: f["reason"] for f in r.failed} == {
        "Board_Minutes_Locked.pdf": "PDF is password protected",
        "Corrupt_Report.pdf": "PDF is corrupt or unreadable"}
    assert {f["file"].split("/")[-1] for f in r.skipped} == {"Empty_Notes.txt", "Office_Photo.png"}
    assert "Leadership" not in str(r.summary())
    assert drive.calls.count("export") == 2


async def test_second_sync_downloads_nothing(service, drive):
    await service.sync.run()
    version, encoded = service.sync.index_version, service.embedder.encoded
    drive.calls.clear()
    r = await service.sync.run()
    assert r.unchanged == 16 and r.chunks_written == 0
    assert not {"download", "export"} & set(drive.calls)
    assert (service.sync.index_version, service.embedder.encoded) == (version, encoded)


async def test_edit_rename_delete(service, drive):
    await service.sync.run()
    drive.edit("Refund_Policy.pdf", (SAMPLE / "sync_changes/Refund_Policy.pdf").read_bytes())
    drive.rename("IT_Security_SOP.txt", "SOP-SEC-014.txt")
    drive.trash("Leave_Policy")
    drive.calls.clear()
    encoded = service.embedder.encoded
    r = await service.sync.run()

    assert r.updated == ["Policies/Refund_Policy.pdf"]
    assert r.metadata_only == ["SOPs/IT_Security_SOP.txt -> SOPs/SOP-SEC-014.txt"]
    assert r.deleted == ["HR/Leave_Policy"]
    assert drive.calls.count("download") == 1 and service.embedder.encoded == encoded + 1
    current = Filters()
    assert "10 days" in texts(service, "refund", current)
    assert "14 days" not in texts(service, "refund", current)
    assert "Intern" not in texts(service, "intern earned leaves")
    names = {c.file_name for c, _ in service.store.keyword_search("laptop", 9, current)}
    assert "SOP-SEC-014.txt" in names and "IT_Security_SOP.txt" not in names


async def test_moving_a_file_into_restricted_hides_it_at_once(service, drive):
    await service.sync.run()
    drive.move("Refund_Policy.pdf", "Restricted")
    r = await service.sync.run()
    assert len(r.metadata_only) == 1
    assert "POL-REF-002" not in texts(service, "refund", Filters())
    assert "POL-REF-002" in texts(service, "refund", Filters(include_restricted=True))


async def test_restricting_applies_even_if_the_new_version_cannot_be_downloaded(service, drive):
    await service.sync.run()
    drive.move("Refund_Policy.pdf", "Restricted")
    drive.edit("Refund_Policy.pdf", b"%PDF new")
    drive.broken.add(drive.id("Refund_Policy.pdf"))
    await service.sync.run()
    assert "14 days" not in texts(service, "refund", Filters())


async def test_failed_download_keeps_old_text_and_is_retried(service, drive):
    await service.sync.run()
    drive.edit("Refund_Policy.pdf", (SAMPLE / "sync_changes/Refund_Policy.pdf").read_bytes())
    drive.broken.add(drive.id("Refund_Policy.pdf"))
    r = await service.sync.run()
    assert "will retry" in r.failed[0]["reason"]
    assert "14 days" in texts(service, "refund", Filters())
    drive.broken.clear()
    r = await service.sync.run()
    assert r.updated == ["Policies/Refund_Policy.pdf"]
    assert "10 days" in texts(service, "refund", Filters())


async def test_new_version_without_text_removes_the_old_text(service, drive):
    await service.sync.run()
    drive.edit("Refund_Policy.pdf", b"not a pdf")
    await service.sync.run()
    assert "14 days" not in texts(service, "refund", Filters())


async def test_listing_failure_deletes_nothing(service, drive):
    await service.sync.run()
    before = service.store.count()
    drive.fail_next = [404]
    with pytest.raises(DriveError):
        await service.sync.run()
    assert service.store.count() == before


async def test_connector_pages_retries_and_validates(connector, drive, settings):
    drive.fail_next = [429, 503]
    async with connector() as c:
        files = await c.list_files()
    assert len(files) == 16 and drive.calls.count("list") > 7
    assert next(f for f in files if f.file_name == "Leave_Policy").path == "HR/Leave_Policy"
    settings.drive_folder_id = "missing"
    with pytest.raises(DriveError, match="404"):
        async with connector() as c:
            await c.list_files()


async def test_changed_settings_or_lost_index_force_a_rebuild(service, settings):
    first = await service.sync.run()
    settings.chunk_chars = 600
    assert (await service.sync.run()).chunks_written > first.chunks_written
    service.store.reset()
    assert (await service.sync.run()).chunks_written > first.chunks_written


def test_no_auth_is_refused_for_the_real_api():
    with pytest.raises(DriveError):
        load_credentials(Settings(_env_file=None, drive_auth="none",
                                  drive_api_base="https://www.googleapis.com/drive/v3"))


async def test_token_is_sent(settings):
    seen = []

    class Creds:
        valid, token = False, None

        def refresh(self, _):
            self.valid, self.token = True, "t0k"

    async def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={})
    c = GoogleDriveConnector(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    c.creds = Creds()
    await asyncio.gather(c._get("/files", {}), c._get("/files", {}))
    assert seen == ["Bearer t0k"] * 2
