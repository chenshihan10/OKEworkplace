'use strict';

/** 数据停更告警判定（与 backend/app/services/health_monitor.py 保持一致）。 */
function shouldAlertStale(dataAge, threshold, lastAlertTs, now, cooldownSeconds = 600) {
  if (dataAge === null || dataAge === undefined) return false;
  if (!threshold || threshold <= 0 || dataAge < threshold) return false;
  return lastAlertTs === null || lastAlertTs === undefined
    || (now - lastAlertTs) >= cooldownSeconds;
}

module.exports = { shouldAlertStale };
