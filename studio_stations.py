"""Queue estimates and admin-only summaries from the same resident leases as dispatch."""
import statistics

import flow_pages
import studio_orders

ORDER = """COALESCE(archived,0) ASC, CASE WHEN shots LIKE '%"end_frame"%' THEN 0 ELSE 1 END,
           COALESCE(precision,'quantized')='image-bf16' ASC, COALESCE(queue_at,created),rowid"""
VIDEO = "renderer='flow' AND precision='quantized' AND engine IN ('flow','auto')"


def priority(c):
    # Lend the idle slot to visitors, but return it at the next safe claim.
    if studio_orders.config(c)['reserve'] and not c.execute(
            f"SELECT 1 FROM jobs WHERE {VIDEO} AND state='running' AND visitor IS NULL LIMIT 1").fetchone():
        return 'visitor IS NOT NULL,'
    return ''


def estimate(c, data, t, ctx):
    if ctx is not None and '_flow_wait' in ctx:
        return ctx['_flow_wait']
    pages = flow_pages.status(data, t) or {}
    samples = [r[0] for r in c.execute("""SELECT j.updated-s.claimed FROM station_jobs s
        JOIN jobs j ON j.id=s.job WHERE j.state='done' AND j.updated>s.claimed
        ORDER BY s.claimed DESC LIMIT 40""")]
    period = max(20, int(statistics.median(samples))) if samples else 90
    eta = [0 if v=='ready' else period for v in pages.values()]
    active = c.execute(f"SELECT count(*) FROM jobs WHERE state='running' AND {VIDEO}").fetchone()[0]
    for _ in range(max(0, min(active,len(eta))-eta.count(period))):
        eta[eta.index(0)] = period
    out = {}
    for pos, row in enumerate(c.execute(f"""SELECT id,queue_at FROM jobs WHERE state='queued'
            AND {VIDEO} ORDER BY (queue_at>?) IS TRUE,{priority(c)}{ORDER}""", (t,)), 1):
        wait = None
        if eta:
            idx = eta.index(min(eta))
            wait = max(eta[idx], (row['queue_at'] or 0)-t)
            eta[idx] = wait+period
        out[row['id']] = dict(queue_position=pos, queue_wait_sec=wait, queue_lanes=len(pages))
    if ctx is not None:
        ctx['_flow_wait'] = out
    return out


def overview(c, srv, now):
    pages = flow_pages.status(srv.DATA, now) or {}
    stations = []
    for lane in (1,2):
        recent = c.execute("""SELECT max(j.updated) FROM station_jobs s JOIN jobs j ON s.job=j.id
            WHERE s.lane=? AND j.state='done'""", (lane,)).fetchone()
        current = c.execute("""SELECT j.id,s.claimed FROM station_jobs s JOIN jobs j ON j.id=s.job
            WHERE s.lane=? AND j.state='running' ORDER BY s.claimed DESC LIMIT 1""", (lane,)).fetchone()
        page = pages.get(lane, 'offline')
        try:
            age = max(0, now-int((flow_pages.directory(srv.DATA)/str(lane)).stat().st_mtime))
        except OSError:
            age = None
        if page=='ready' and current:
            page='busy'
        stations.append(dict(label='AB'[lane-1], state=page, age=age,
                             reason=flow_pages.gap(srv.DATA,lane,now) if page=='offline' and age is not None and age<50 else None,
                             job=current[0] if current else None, since=current[1] if current else None,
                             success=recent[0] if recent else None))
    return dict(stations=stations, last_in=c.execute(f"SELECT MAX(created) FROM jobs WHERE {VIDEO}").fetchone()[0],
                policy=studio_orders.config(c), spent=studio_orders.budget(c,None,now)[0])
