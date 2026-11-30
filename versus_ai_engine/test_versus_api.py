import asyncio
from fastapi.testclient import TestClient
from versus_ai_engine.server import app

client = TestClient(app)

def test_endpoints():
    print("Testing /health...")
    r = client.get("/health")
    assert r.status_code == 200, f"/health error: {r.text}"
    print("  -> OK:", r.json())

    print("Testing /providers...")
    r = client.get("/providers")
    assert r.status_code == 200
    providers = r.json()
    assert len(providers) >= 200
    print(f"  -> OK: {len(providers)} providers returned")

    print("Testing /api/projects...")
    r = client.get("/api/projects")
    assert r.status_code == 200
    projects = r.json()["projects"]
    assert len(projects) >= 1
    print(f"  -> OK: {len(projects)} projects returned")

    print("Testing /api/projects/{id}/knowledge/sources...")
    proj_id = projects[0]["id"]
    r = client.get(f"/api/projects/{proj_id}/knowledge/sources")
    assert r.status_code == 200
    sources = r.json()["sources"]
    print(f"  -> OK: {len(sources)} sources in project {proj_id}")

    print("Testing /api/agents...")
    r = client.get("/api/agents")
    assert r.status_code == 200
    agents = r.json()["agents"]
    assert len(agents) >= 4
    print(f"  -> OK: {len(agents)} agents returned")

    print("Testing /api/teams...")
    r = client.get("/api/teams")
    assert r.status_code == 200
    team = r.json()["team"]
    assert team is not None
    print(f"  -> OK: Team '{team['name']}' with {len(team.get('members', []))} members")

    print("Testing /api/sessions...")
    r = client.get("/api/sessions")
    assert r.status_code == 200
    sessions = r.json()["sessions"]
    assert len(sessions) >= 1
    sess_id = sessions[0]["id"]
    print(f"  -> OK: {len(sessions)} sessions, first is '{sess_id}'")

    print("Testing /api/sessions/{sess_id}...")
    r = client.get(f"/api/sessions/{sess_id}")
    assert r.status_code == 200
    sess = r.json()["session"]
    print(f"  -> OK: session '{sess['title']}', tasks: {len(sess.get('tasks', []))}, approvals: {len(sess.get('approvals', []))}")

    print("Testing /api/settings...")
    r = client.get("/api/settings")
    assert r.status_code == 200
    settings = r.json()["settings"]
    print(f"  -> OK: language={settings['language']}, theme={settings['theme']}")

    print("Testing /api/billing/status...")
    r = client.get("/api/billing/status")
    assert r.status_code == 200
    billing = r.json()
    assert billing["status"] == "REQUIRES_OWNER_CONFIG"
    print(f"  -> OK: status={billing['status']}, explanation={billing['explanation'][:40]}...")

    print("Testing UI / and /versus/ endpoints...")
    r1 = client.get("/")
    assert r1.status_code == 200 and "versus" in r1.text.lower()
    r2 = client.get("/versus/")
    assert r2.status_code == 200 and "versus" in r2.text.lower()
    print("  -> OK: Web UI loaded successfully on both / and /versus/")

    print("\nALL 10 API TEST SUITES PASSED CLEANLY!")

if __name__ == "__main__":
    test_endpoints()
