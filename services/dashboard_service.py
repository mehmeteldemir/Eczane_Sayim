"""Gösterge paneli (dashboard) iş kuralları."""
from datetime import date, timedelta

import config
import db
import server
from core_time import FMT, now, now_str
from repositories.dashboard_repository import DashboardRepository
from services.system_service import get_lan_ips


class DashboardService:
    """Açık oturumlar, günlük KPI'lar ve saatlik aktivite verilerini derler."""

    def __init__(self, conn_factory=None, repo_cls=DashboardRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def get_dashboard(self, session_id: int | None) -> dict:
        """Dashboard görünümü için tüm metrik ve listeleri hesaplar."""
        now_dt = now()
        today_start = now_dt.strftime("%Y-%m-%d") + " 00:00:00"
        since_15m = (now_dt - timedelta(minutes=15)).strftime(FMT)
        today_iso = date.today().isoformat()
        soon_iso = (date.today() + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat()

        cur_hour = now_dt.replace(minute=0, second=0, microsecond=0)
        start_hour = cur_hour - timedelta(hours=11)

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sc = repo.session_counts()
            td = repo.today_totals(today_start)
            scans_15m = repo.scans_since(since_15m)
            catalog_products = repo.catalog_count()
            active_pharmacies = repo.active_pharmacy_count()
            exp = repo.open_expiry_summary(today_iso, soon_iso)

            open_rows = repo.list_open_sessions()
            progress_pairs = [(r["id"], r["stock_import_id"]) for r in open_rows if r["stock_import_id"]]
            progress_map = (
                repo.batch_session_stock_progress(progress_pairs)
                if hasattr(repo, "batch_session_stock_progress")
                else {sid: repo.session_stock_progress(imp, sid) for sid, imp in progress_pairs}
            )
            open_sessions = []
            for r in open_rows:
                item = {
                    "id": r["id"],
                    "name": r["name"],
                    "pharmacy_id": r["pharmacy_id"],
                    "pharmacy_name": r["pharmacy_name"],
                    "pharmacy_district": r["pharmacy_district"],
                    "stock_name": r["stock_name"],
                    "scans": r["scans"],
                    "units": r["units"],
                    "distinct_products": r["distinct_products"],
                    "active_users": r["active_users"],
                    "last_scan": r["last_scan"],
                }
                if r["stock_import_id"]:
                    sp, cs = progress_map.get(r["id"], (0, 0))
                    item["stock_products"] = sp
                    item["counted_of_stock"] = cs
                    item["counted_pct"] = round(100.0 * cs / sp, 1) if sp else 0.0
                open_sessions.append(item)

            raw_hourly = repo.hourly_activity(start_hour.strftime(FMT))
            hourly = []
            for idx in range(12):
                hdt = start_hour + timedelta(hours=idx)
                sc_h, un_h = raw_hourly.get(hdt.strftime("%Y-%m-%d %H"), (0, 0))
                hourly.append({"hour": hdt.strftime("%H:00"), "scans": sc_h, "units": un_h})

            areas = [dict(r) for r in repo.area_breakdown(session_id)]

            top_scope = "today"
            top_rows = repo.top_users_today(today_start)
            if not top_rows:
                top_scope = "open_sessions"
                top_rows = repo.top_users_open_sessions()
            top_users = [dict(r) for r in top_rows]

        return {
            "kpis": {
                "open_sessions": sc["open_cnt"],
                "total_sessions": sc["total"],
                "scans_today": td["scans"],
                "units_today": td["units"],
                "scans_last_15m": scans_15m,
                "rate_per_min": round(scans_15m / 15.0, 1),
                "active_users_today": td["active_users"],
                "catalog_products": catalog_products,
                "active_pharmacies": active_pharmacies,
                "expired_units": exp["expired_units"],
                "near_expiry_units": exp["near_units"],
            },
            "open_sessions": open_sessions,
            "hourly": hourly,
            "areas": areas,
            "top_users": top_users,
            "top_users_scope": top_scope,
            "network": {
                "port": config.PORT,
                "lan_urls": [server.build_url(ip) for ip in get_lan_ips()],
            },
            "server_time": now_str(),
        }
