import statistics, time
from app.local.egress import gate
async def test_time(app, rows):
    took = []
    for n in range(300):
        began = time.perf_counter()
        async with gate.going_out(gate.PAGE, to="a.test", text="when does the lantern market open " * 3, at="https://a.test/hours"):
            took.append((time.perf_counter() - began) * 1000)
    await rows()
    async with app.state.store.pool.connection() as conn:
        size = (await (await conn.execute("SELECT pg_total_relation_size('egress_log') / 300")).fetchone())[0]
    took.sort()
    assert False, f"TIME median {statistics.median(took):.2f} ms, 95 percent {took[285]:.2f} ms, slowest {took[-1]:.2f} ms, bytes each {size}"
