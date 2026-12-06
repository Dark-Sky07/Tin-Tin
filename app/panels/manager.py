"""
TinTin VPN Bot - Panel Manager
Selects best panel for a plan, handles failover & load balancing (VIP).
"""
import logging
from typing import Optional

from app.database import Panel, Plan, PlanPanel, SessionLocal
from app.panels.base import PanelAdapter, PanelResult
from app.panels.marzban import MarzbanAdapter
from app.panels.xui import XuiAdapter

logger = logging.getLogger(__name__)

MARZBAN_TYPES = {"marzban", "pasarguard", "phoenix", "alireza", "marzban_panel"}
XUI_TYPES = {"xui", "3x-ui", "3xui", "x-ui", "alireza_xui"}


def get_adapter(panel: Panel) -> PanelAdapter:
    ptype = (panel.panel_type or "marzban").lower()
    if ptype in XUI_TYPES:
        return XuiAdapter(panel.base_url, panel.username, panel.password, panel.api_token)
    # Default: Marzban family
    return MarzbanAdapter(panel.base_url, panel.username, panel.password, panel.api_token)


class PanelManager:
    """Manages panel selection and operations."""

    @staticmethod
    def get_panels_for_plan(plan_id: int) -> list[Panel]:
        """Get active panels mapped to a plan, ordered by priority."""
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
                .order_by(PlanPanel.priority.asc())
                .all()
            )
            panels = []
            for r in rows:
                p = db.get(Panel, r.panel_id)
                if p and p.is_active:
                    panels.append(p)
            # If no mapping, fallback to all active panels (ordered by priority)
            if not panels:
                panels = (
                    db.query(Panel)
                    .filter(Panel.is_active == True)
                    .order_by(Panel.priority.asc())
                    .all()
                )
            # FREE edition can use only one active panel; VIP enables failover/multi-panel.
            if not is_vip:
                panels = panels[:1]
            # Detach to avoid session issues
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
    ) -> tuple[Optional[Panel], PanelResult]:
        """
        Try panels in priority order until one succeeds (failover).
        Returns (panel, result).
        """
        panels = PanelManager.get_panels_for_plan(plan_id)
        if not panels:
            return None, PanelResult(success=False, message="هیچ پنل فعالی برای این پلن تنظیم نشده است")

        last_result = PanelResult(success=False, message="همه پنل‌ها ناموفق بودند")
        for panel in panels:
            # Check max users
            if panel.max_users and panel.max_users > 0 and panel.current_users >= panel.max_users:
                logger.warning("Panel %s reached max users", panel.name)
                continue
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
                    # Update current_users counter
                    db = SessionLocal()
                    try:
                        p = db.get(Panel, panel.id)
                        if p:
                            p.current_users = (p.current_users or 0) + 1
                            db.commit()
                    finally:
                        db.close()
                    return panel, result
                last_result = result
                logger.warning("Panel %s create failed: %s", panel.name, result.message)
            except Exception as e:
                logger.exception("Panel %s error", panel.name)
                last_result = PanelResult(success=False, message=str(e))
            finally:
                await adapter.close()
        return None, last_result

    @staticmethod
    async def operate_on_panel(panel_id: int, operation: str, **kwargs) -> PanelResult:
        """Generic operation on a specific panel."""
        db = SessionLocal()
        try:
            panel = db.get(Panel, panel_id)
            if not panel:
                return PanelResult(success=False, message="پنل یافت نشد")
            db.expunge(panel)
        finally:
            db.close()

        adapter = get_adapter(panel)
        try:
            method = getattr(adapter, operation, None)
            if not method:
                return PanelResult(success=False, message=f"عملیات {operation} پشتیبانی نمی‌شود")
            return await method(**kwargs)
        finally:
            await adapter.close()
