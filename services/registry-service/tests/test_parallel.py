from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from problems import assert_problem

DEMO_COOPERATIVE = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"
NORTH_BLOCK = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"
SEEDED_PLOT_IDS = [
    NORTH_BLOCK,
    "d9a4e2c1-5e3f-4b6a-9c33-2e7f4a803003",
    "e0b5f3d2-6f40-4c7b-8d44-3f8a5b914004",
    "f1c6a4e3-7051-4d8c-9e55-4a9b6c025005",
]

VALID_BODY = {
    "farm_id": DEMO_COOPERATIVE,
    "name": "Parallel block",
    "area_m2": 1000,
    "crop_id": "tomato",
    "planting_date": "2026-03-01",
    "soil_id": "loam",
    "row_spacing_m": 1.5,
    "emitter_spacing_m": 0.4,
    "emitter_id": "dripnet-pc-1.0",
    "lat": 31.25,
    "lon": 34.79,
}


def test_200_parallel_list_requests_all_return_200(client: TestClient) -> None:
    with ThreadPoolExecutor(max_workers=20) as pool:
        responses = list(pool.map(lambda _: client.get("/v1/plots"), range(200)))

    assert [r.status_code for r in responses] == [200] * 200
    first = responses[0].json()
    assert [plot["id"] for plot in first] == SEEDED_PLOT_IDS
    assert all(r.json() == first for r in responses)


def test_20_parallel_creates_with_same_name_give_one_201_and_19_409(client: TestClient) -> None:
    with ThreadPoolExecutor(max_workers=20) as pool:
        responses = list(pool.map(lambda _: client.post("/v1/plots", json=VALID_BODY), range(20)))

    created = [r for r in responses if r.status_code == 201]
    conflicts = [r for r in responses if r.status_code != 201]
    assert len(created) == 1
    assert len(conflicts) == 19
    body = created[0].json()
    assert body == {**VALID_BODY, "id": body["id"]}
    for response in conflicts:
        assert_problem(response, 409, "CONFLICT", "Plot name already exists in this farm")
    farm_plots = client.get("/v1/plots", params={"farm_id": DEMO_COOPERATIVE}).json()
    assert [plot["id"] for plot in farm_plots if plot["name"] == VALID_BODY["name"]] == [body["id"]]


def test_20_parallel_deletes_of_one_plot_give_one_204_and_19_404(client: TestClient) -> None:
    with ThreadPoolExecutor(max_workers=20) as pool:
        responses = list(pool.map(lambda _: client.delete(f"/v1/plots/{NORTH_BLOCK}"), range(20)))

    deleted = [r for r in responses if r.status_code == 204]
    missing = [r for r in responses if r.status_code != 204]
    assert len(deleted) == 1
    assert deleted[0].content == b""
    assert len(missing) == 19
    for response in missing:
        assert_problem(response, 404, "NOT_FOUND", "Plot not found")
    assert_problem(client.get(f"/v1/plots/{NORTH_BLOCK}"), 404, "NOT_FOUND", "Plot not found")


def test_farm_delete_racing_plot_creates_gives_only_expected_statuses(client: TestClient) -> None:
    farm_id = client.post("/v1/farms", json={"name": "Racing farm"}).json()["id"]

    def delete_farm():
        return client.delete(f"/v1/farms/{farm_id}")

    def create_plot(index: int):
        body = {**VALID_BODY, "farm_id": farm_id, "name": f"Race block {index}"}
        return client.post("/v1/plots", json=body)

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(delete_farm)] + [pool.submit(create_plot, i) for i in range(19)]
        responses = [future.result() for future in futures]

    farm_delete, plot_creates = responses[0], responses[1:]
    assert {r.status_code for r in responses} <= {201, 204, 404, 409}
    created_ids = sorted(r.json()["id"] for r in plot_creates if r.status_code == 201)
    remaining = sorted(plot["id"] for plot in client.get("/v1/plots", params={"farm_id": farm_id}).json())
    if farm_delete.status_code == 204:
        # The farm went first: every later create found no farm, and nothing was left behind.
        assert farm_delete.content == b""
        assert created_ids == []
        assert remaining == []
        for response in plot_creates:
            assert_problem(response, 404, "NOT_FOUND", "Farm not found")
        assert_problem(client.get(f"/v1/farms/{farm_id}"), 404, "NOT_FOUND", "Farm not found")
    else:
        # A plot got in first: the farm stays, with exactly the plots whose create succeeded.
        assert_problem(farm_delete, 409, "CONFLICT", "Farm has plots")
        assert created_ids
        assert remaining == created_ids
        assert client.get(f"/v1/farms/{farm_id}").json() == {"id": farm_id, "name": "Racing farm"}
