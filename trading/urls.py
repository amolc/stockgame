from django.urls import path
from trading import views

app_name = 'trading'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('', views.dashboard_view, name='dashboard'),
    path('strategy/<str:strategy_slug>/', views.strategy_detail_view, name='strategy_detail'),
    path('accounts/', views.accounts_view, name='accounts'),
    path('accounts/<int:account_id>/', views.account_detail_view, name='account_detail'),
    path('bots/<int:bot_id>/trades-chart/', views.bot_trades_chart_view, name='bot_trades_chart'),
    path('bots/<int:bot_id>/simulate/', views.bot_simulate_view, name='bot_simulate'),
    path('bots/<int:bot_id>/compare/', views.bot_compare_view, name='bot_compare'),
    path('api/bot/<int:bot_id>/trades-replay/', views.api_bot_trades_replay_view, name='api_bot_trades_replay'),
    path('api/bot/<int:bot_id>/simulate/', views.api_bot_simulate_view, name='api_bot_simulate'),
    path('api/bot/<int:bot_id>/simulate/ai/', views.api_bot_simulate_ai_view, name='api_bot_simulate_ai'),
    path('api/bot/<int:bot_id>/simulate/ai/history/', views.api_bot_simulate_ai_history_view, name='api_bot_simulate_ai_history'),
    path('binance-setup/', views.binance_setup_view, name='binance_setup'),
    path('api/status/', views.api_status_view, name='api_status'),
    path('api/backtest/', views.api_backtest_view, name='api_backtest'),
    path('api/trigger-cycle/', views.trigger_cycle_view, name='trigger_cycle'),
    path('api/accounts/create/', views.create_account_view, name='create_account'),
    path('api/accounts/<int:account_id>/update/', views.update_account_view, name='update_account'),
    path('api/accounts/<int:account_id>/test/', views.test_account_view, name='test_account'),
    path('api/accounts/<int:account_id>/toggle/', views.toggle_account_view, name='toggle_account'),
    path('api/accounts/<int:account_id>/seed-symbols/', views.seed_account_symbols_view, name='seed_account_symbols'),
    path('api/accounts/<int:account_id>/toggle-bots/', views.toggle_account_bots_view, name='toggle_account_bots'),
    path('api/accounts/<int:account_id>/sync-positions/', views.sync_account_positions_view, name='sync_account_positions'),
    path('api/accounts/<int:account_id>/ai-optimize/', views.api_account_ai_optimize_view, name='api_account_ai_optimize'),
    path('api/accounts/<int:account_id>/watchlist/', views.api_account_watchlist_view, name='api_account_watchlist'),
    path('api/accounts/<int:account_id>/watchlist/<int:item_id>/delete/', views.api_account_watchlist_delete_view, name='api_account_watchlist_delete'),
    path('api/accounts/<int:account_id>/watchlist/<int:item_id>/add-bot/', views.api_account_watchlist_add_bot_view, name='api_account_watchlist_add_bot'),
    path('api/market/klines/', views.api_market_klines_view, name='api_market_klines'),
    path('api/bot/create/', views.create_bot_view, name='create_bot'),
    path('api/bot/<int:bot_id>/update/', views.update_bot_view, name='update_bot'),
    path('api/bot/<int:bot_id>/toggle/', views.toggle_bot_view, name='toggle_bot'),
]
