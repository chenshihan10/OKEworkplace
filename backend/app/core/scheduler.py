import atexit
import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from app.core.config import settings
from app.services.backup_service import backup_service
from app.services.future_validator import future_validator
from app.services.maintenance_service import maintenance_service
from app.services.market_service import market_service
from app.services.multi_timeframe_service import multi_timeframe_service
from app.services.order_flow_service import order_flow_service


scheduler = BackgroundScheduler()

ACCOUNT_JOB_IDS = ("account_refresh", "account_fills", "account_config", "account_prune")


def sync_account_jobs() -> None:
    """按当前授权状态注册/注销实盘只读任务。

    无授权 profile 且未显式开启时，不注册任务，保持零外部请求；
    运行中接入或移除授权时由凭证接口再次调用本函数。
    """
    if not scheduler.running:
        return
    from app.services.credential_service import credential_service

    if not (settings.private_read_enabled or credential_service.has_active_profile()):
        for job_id in ACCOUNT_JOB_IDS:
            try:
                scheduler.remove_job(job_id)
            except Exception:  # noqa: BLE001 —— 任务不存在即视为已注销
                pass
        return

    from app.services.account_service import get_account_service

    account_service = get_account_service()
    scheduler.add_job(
        account_service.refresh_all,
        "interval",
        seconds=settings.account_poll_seconds,
        id="account_refresh",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=15),
    )
    scheduler.add_job(
        account_service.sync_fills,
        "interval",
        seconds=settings.account_fills_poll_seconds,
        id="account_fills",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=30),
    )
    scheduler.add_job(
        account_service.refresh_config,
        "interval",
        seconds=settings.account_config_poll_seconds,
        id="account_config",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=20),
    )
    scheduler.add_job(
        account_service.prune,
        "interval",
        hours=6,
        id="account_prune",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


def _refresh_risk_scale() -> None:
    """下行风险刻度：按天缓存，未过期时直接跳过（不会产生请求）。"""
    from app.services.downside_risk_service import downside_risk_service
    from app.services.prediction_logger import prediction_logger

    symbols = [item.symbol for item in market_service.list_watch_items()]
    downside_risk_service.refresh_all(symbols)
    # 冷启动期间写下的空刻度在这里补齐（只用预测日之前的快照，不会穿越）
    try:
        result = prediction_logger.backfill_risk_scale()
        if result.get("filled"):
            logging.getLogger(__name__).info("risk scale backfilled: %s", result)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).warning("risk scale backfill skipped: %s", exc)


def stop_scheduler() -> None:
    """安全停止调度器，避免关闭时出现 'cannot schedule new futures after shutdown'"""
    if scheduler.running:
        scheduler.shutdown(wait=False)


# 注册 atexit 在解释器清理前先停止调度器
atexit.register(stop_scheduler)


def start_scheduler() -> None:
    if scheduler.running:
        return
    scheduler.add_job(
        market_service.refresh_all,
        "interval",
        seconds=settings.poll_interval_seconds,
        id="refresh_all_markets",
        replace_existing=True,
        max_instances=3,
        misfire_grace_time=20,
    )
    # signals 保留策略：分批删除超期数据，避免一次性长事务锁库
    scheduler.add_job(
        maintenance_service.prune_signals,
        "interval",
        minutes=settings.signal_cleanup_interval_minutes,
        id="prune_signals",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=60),
    )
    # Future Validator：每 60 秒扫描到期预测；首跑提前到启动后 30 秒（等价启动补算）
    scheduler.add_job(
        future_validator.verify_due,
        "interval",
        seconds=settings.verify_interval_seconds,
        id="verify_predictions",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=30),
    )
    # 多周期旁路：独立线程池与节奏，不挤占 5 秒主循环
    if settings.mtf_enabled:
        scheduler.add_job(
            multi_timeframe_service.refresh_all,
            "interval",
            seconds=settings.mtf_interval_seconds,
            id="mtf_refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(seconds=10),
        )
    # 订单流 REST 采样：全部关注币种统一 10 秒一轮
    if settings.orderflow_enabled:
        scheduler.add_job(
            order_flow_service.refresh_all,
            "interval",
            seconds=settings.orderflow_interval_seconds,
            id="orderflow_refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(seconds=15),
        )
        # 采样落库：默认 5 分钟一条，避免每 10 秒写库
        scheduler.add_job(
            order_flow_service.persist_snapshots,
            "interval",
            minutes=settings.orderflow_snapshot_minutes,
            id="orderflow_snapshot",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(minutes=1),
        )
    # 实盘只读：按当前授权状态注册任务；无凭证时不注册，服务内部也会直接跳过
    sync_account_jobs()
    # 下行风险刻度（HAR + RS⁻）：每 30 分钟检查一次，实际按天/按 6 小时缓存刷新
    if settings.risk_scale_enabled:
        scheduler.add_job(
            _refresh_risk_scale,
            "interval",
            minutes=30,
            id="risk_scale_refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(seconds=90),
        )
    # 自动备份：每 5 分钟检查一次；运行满 5 分钟首跑，之后按累计运行时长触发，数据无变化则跳过
    scheduler.add_job(
        backup_service.maybe_backup,
        "interval",
        minutes=5,
        id="auto_backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
