from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _ingest(organization_id: str = "org-a") -> dict:
    response = client.post(
        "/api/v1/documents/ingest",
        headers={"X-Organization-Id": organization_id},
        json={
            "title": "空压机维修规范",
            "equipment_model": "compressor-002",
            "version": "1.0",
            "content": "概述\n\n---PAGE---\n\n排气温度过高排查：冷却器、油位。",
        },
    )
    assert response.status_code == 200
    return response.json()


def test_search_evidence_includes_equipment_model():
    _ingest()
    response = client.post(
        "/api/v1/search",
        headers={"X-Organization-Id": "org-a"},
        json={"query": "排气温度过高", "equipment_model": "compressor-002"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] >= 1
    assert body["results"][0]["equipment_model"] == "compressor-002"


def test_citation_lookup_returns_unified_locator():
    ingested = _ingest()
    search = client.post(
        "/api/v1/search",
        headers={"X-Organization-Id": "org-a"},
        json={"query": "排气温度过高", "equipment_model": "compressor-002"},
    ).json()
    evidence = search["results"][0]

    response = client.get(
        f"/api/v1/documents/{ingested['document_id']}"
        f"/chunks/{evidence['chunk_index']}",
        headers={"X-Organization-Id": "org-a"},
    )

    assert response.status_code == 200
    citation = response.json()
    assert citation["id"] == evidence["id"]
    assert citation["document_id"] == ingested["document_id"]
    assert citation["equipment_model"] == "compressor-002"
    assert citation["version"] == "1.0"
    assert citation["title"] == "空压机维修规范"
    assert citation["page"] == evidence["page"]
    assert citation["chunk_index"] == evidence["chunk_index"]
    assert citation["snippet"]


def test_citation_lookup_isolated_by_organization():
    ingested = _ingest("org-a")

    response = client.get(
        f"/api/v1/documents/{ingested['document_id']}/chunks/0",
        headers={"X-Organization-Id": "org-b"},
    )

    assert response.status_code == 404


def test_citation_lookup_unknown_chunk_returns_404():
    ingested = _ingest("org-a")

    response = client.get(
        f"/api/v1/documents/{ingested['document_id']}/chunks/999",
        headers={"X-Organization-Id": "org-a"},
    )

    assert response.status_code == 404
