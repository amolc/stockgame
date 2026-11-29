/**
 * PM2 Process Manager Configuration for StockGame (50-Account Event-Driven Architecture)
 *
 * - `stockgame`             : Web dashboard via runstockgame.sh (127.0.0.1:15500)
 * - `stockgame-ws-hub`      : Centralized Binance WebSocket Hub (writes to Redis & dispatches Celery on candle close)
 * - `stockgame-celery`      : Celery worker pool via runstockgamecelery.sh (parallel per-account execution)
 * - `stockgame-celery-beat` : Celery Beat scheduler via runstockgamecelerybeat.sh (5m safety-net reconciliation)
 *
 * Usage:
 *   pm2 start ecosystem.config.js   (Start all services)
 *   pm2 status                      (Check status & CPU/RAM)
 *   pm2 logs                        (View live logs)
 *   pm2 restart all                 (Restart after a deploy)
 *   pm2 stop all                    (Stop all processes)
 */

module.exports = {
  apps: [
    {
      name: "stockgame",
      script: "./runstockgame.sh",
      interpreter: "bash",
      cwd: __dirname,
      autorestart: true,
      watch: false,
      max_memory_restart: "350M",
      restart_delay: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        DJANGO_SETTINGS_MODULE: "stockgame.settings",
        BINANCE_USE_WEBSOCKET: "false"
      }
    },
    {
      name: "stockgame-ws-hub",
      script: "./runwshub.sh",
      interpreter: "bash",
      cwd: __dirname,
      autorestart: true,
      watch: false,
      max_memory_restart: "350M",
      restart_delay: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        DJANGO_SETTINGS_MODULE: "stockgame.settings",
        BINANCE_USE_WEBSOCKET: "true",
        WS_SYNC_INTERVAL: "30"
      }
    },
    {
      name: "stockgame-celery",
      script: "./runstockgamecelery.sh",
      interpreter: "bash",
      cwd: __dirname,
      autorestart: true,
      watch: false,
      max_memory_restart: "500M",
      restart_delay: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        DJANGO_SETTINGS_MODULE: "stockgame.settings",
        BINANCE_USE_WEBSOCKET: "false",
        CELERY_CONCURRENCY: "4"
      }
    },
    {
      name: "stockgame-celery-beat",
      script: "./runstockgamecelerybeat.sh",
      interpreter: "bash",
      cwd: __dirname,
      autorestart: true,
      watch: false,
      max_memory_restart: "250M",
      restart_delay: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        DJANGO_SETTINGS_MODULE: "stockgame.settings",
        BINANCE_USE_WEBSOCKET: "false"
      }
    }
  ]
};
