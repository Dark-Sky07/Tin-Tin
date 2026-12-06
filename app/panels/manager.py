"""
TinTin VPN Bot - Panel Manager
Selects best panel for a plan, handles failover & load balancing (VIP).
"""
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from app.config import settings
from app.database import Panel, Plan, PlanPanel, SessionLocal, UserConfig
from app.panels.base import PanelAdapter, PanelResult
from app.panels.marzban import MarzbanAdapter
from app.panels.xui import XuiAdapter
from app.utils.security import redact

logger = logging.getLogger(__name__)

MARZBAN_TYPES = {"marzban", "pasarguard", "pasar_guard", "phoenix", "alireza", "marzban_panel", "marzdar"}
XUI_TYPES = {"xui", "3x-ui", "3xui", "x-ui", "alireza_xui", "sanaei"}


def get_adapter(panel: Panel, transport=None) -> PanelAdapter:
    ptype = (panel.panel_type or "marzban").lower()
    kwargs = {
        "username": panel.username,
        "password": panel.password,
        "api_token": panel.api_token,
        "subscription_base_url": getattr(panel, "subscription_base_url", None),
        "timeout": settings.PANEL_TIMEOUT or 20.0,
    }
    if transport is not None:
        kwargs["transport"] = transport
    if ptype in XUI_TYPES:
        return XuiAdapter(panel.base_url, **kwargs)
    # Default: Marzban family (pass flavor for Pasarguard group_ids/reset differences)
    return MarzbanAdapter(panel.base_url, flavor=ptype, **kwargs)


class PanelManager:
    """Manages panel selection and operations."""

    @staticmethod
    def get_panels_for_plan(plan_id: int) -> list[Panel]:
        """Get active panels mapped to a plan, ordered by priority (with capacity headroom)."""
        from app.licensing import Edition, get_edition
        is_vip = get_edition() == Edition.VIP  # read license before opening DB session
        db = SessionLocal()
        try:
            plan = db.get(Plan, plan_id)
            if not plan:
                return []
            rows = (
                db.query(PlanPanel)
                .filter(PlanPanel.plan_id == plan_id)
                .order_by(PlanPanel.priority.asc(), PlanPanel.id.asc())
                .all()
            )
            seen: set[int] = set()
            panels: list[Panel] = []
            for r in rows:
                if r.panel_id in seen:
                    continue
                seen.add(r.panel_id)
                p = db.get(Panel, r.panel_id)
                if p and p.is_active:
                    panels.append(p)
            # If no mapping, fallback to all active panels (ordered by priority)
            if not panels:
                panels = (
                    db.query(Panel)
                    .filter(Panel.is_active.is_(True))
                    .order_by(Panel.priority.asc(), Panel.id.asc())
                    .all()
                )
            # Refresh current_users from actual configs so max_users stays accurate.
            for p in panels:
                actual = db.query(UserConfig).filter(UserConfig.panel_id == p.id).count()
                p.current_users = actual
            # FREE edition can use only one active panel; VIP enables failover/multi-panel.
            if not is_vip:
                panels = panels[:1]
            db.expunge_all()
            return panels
        finally:
            db.close()

    @staticmethod
    def get_inbound_ids(plan_id: int, panel_id: int) -> Optional[list]:
        db = SessionLocal()
        try:
            row = (
                db.query(PlanPanel)
                .filter(PlanPanel.plan_id == plan_id, PlanPanel.panel_id == panel_id)
                .order_by(PlanPanel.priority.asc(), PlanPanel.id.asc())
                .first()
            )
            return row.inbound_ids if row else None
        finally:
            db.close()

    @staticmethod
    async def create_user_on_best_panel(
        plan_id: int,
        username: str,
        traffic_gb: float,
        days: int,
        protocol: str = "vless",
        on_attempt: Optional[Callable[[int], None]] = None,
    ) -> tuple[Optional[Panel], PanelResult]:
        """
        Try panels in priority order until one succeeds (VIP failover).

        IMPORTANT: If a panel returns `error_kind == "ambiguous"` (network timeout during
        POST create), failover STOPS immediately and that panel is returned alongside the
        failed result so the caller checks that same panel on retry instead of creating
        duplicate accounts across panels.
        """
        panels = PanelManager.get_panels_for_plan(plan_id)
        if not panels:
            return None, PanelResult(success=False, message="هیچ پنل فعالی برای این پلن تنظیم نشده است", error_kind="bad_request")

        last_result = PanelResult(success=False, message="همه پنل‌ها ناموفق بودند", error_kind="network")
        last_panel: Optional[Panel] = None
        for panel in panels:
            last_panel = panel
            if panel.max_users and panel.max_users > 0 and (panel.current_users or 0) >= panel.max_users:
                logger.info("Panel %s (%s) reached max users (%s)", panel.id, panel.name, panel.max_users)
                last_result = PanelResult(success=False, message=f"پنل {panel.name} به سقف ظرفیت رسیده است", error_kind="bad_request")
                continue
            if on_attempt is not None:
                try:
                    on_attempt(panel.id)
                except Exception:
                    logger.exception("on_attempt callback failed for panel %s", panel.id)
            adapter = get_adapter(panel)
            try:
                inbound_ids = PanelManager.get_inbound_ids(plan_id, panel.id)
                result = await adapter.create_user(
                    username=username,
                    traffic_gb=traffic_gb,
                    days=days,
                    protocol=protocol,
                    inbound_ids=inbound_ids,
                )
                if result.success:
                    db = SessionLocal()
                    try:
                        p = db.get(Panel, panel.id)
                        if p:
                            p.current_users = (panel.current_users or 0) + 1
                            p.status = "online"
                            p.last_check = datetime.now(timezone.utc).replace(tzinfo=None)
                            db.commit()
                    finally:
                        db.close()
                    return panel, result
                last_result = result
                logger.warning(
                    "Panel %s (%s) create failed kind=%s: %s",
                    panel.id, panel.name, result.error_kind, redact(result.message),
                )
                if result.error_kind == "ambiguous":
                    return panel, result
            except Exception as e:
                logger.exception("Panel %s unexpected error", panel.name)
                last_result = PanelResult(success=False, message=f"خطای غیرمنتظره: {redact(e)}", error_kind="ambiguous")
                return panel, last_result
            finally:
                await adapter.close()
        return last_panel if last_result.error_kind == "ambiguous" else None, last_result

    @staticmethod
    async def operate_on_panel(panel_id: int, operation: str, **kwargs) -> PanelResult:
        """Generic operation on a specific panel (never raises raw adapter exceptions)."""
        db = SessionLocal()
        try:
            panel = db.get(Panel, panel_id)
            if not panel:
                return PanelResult(success=False, message="پنل یافت نشد", error_kind="not_found")
            db.expunge(panel)
        finally:
            db.close()

        adapter = get_adapter(panel)
        try:
            method = getattr(adapter, operation, None)
            if not method:
                return PanelResult(success=False, message=f"عملیات {operation} پشتیبانی نمی‌شود", error_kind="unsupported")
            return await method(**kwargs)
        except Exception as e:
            logger.warning("Panel %s operation %s raised: %s", panel_id, operation, redact(e))
            return PanelResult(success=False, message=f"خطای ارتباط با پنل: {redact(e)}", error_kind="network")
        finally:
            await adapter.close()
