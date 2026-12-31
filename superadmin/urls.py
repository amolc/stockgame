from django.urls import path

from . import views

app_name = "superadmin"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    # Users
    path("users/", views.user_list, name="users"),
    path("users/new/", views.user_create, name="user_create"),
    path("users/<int:user_id>/edit/", views.user_edit, name="user_edit"),
    path("users/<int:user_id>/delete/", views.user_delete, name="user_delete"),
    # Strategies
    path("strategies/", views.strategy_list, name="strategies"),
    path("strategies/new/", views.strategy_create, name="strategy_create"),
    path("strategies/<int:strategy_id>/edit/", views.strategy_edit, name="strategy_edit"),
    path("strategies/<int:strategy_id>/delete/", views.strategy_delete, name="strategy_delete"),
    # Inbox (contact + automation inquiries)
    path("inquiries/", views.inquiry_list, name="inquiries"),
    path("inquiries/<int:inquiry_id>/", views.inquiry_detail, name="inquiry_detail"),
    path("inquiries/<int:inquiry_id>/toggle/", views.inquiry_toggle, name="inquiry_toggle"),
    path("inquiries/<int:inquiry_id>/delete/", views.inquiry_delete, name="inquiry_delete"),
    # Content collections
    path("content/<str:collection>/", views.content_list, name="content_list"),
    path("content/<str:collection>/new/", views.content_create, name="content_create"),
    path("content/<str:collection>/<slug:slug>/edit/", views.content_edit, name="content_edit"),
    path("content/<str:collection>/<slug:slug>/delete/", views.content_delete, name="content_delete"),
    # Trading accounts
    # Trades
    path("trades/", views.trade_list, name="trades"),
    path("accounts/", views.account_list, name="accounts"),
    path("accounts/new/", views.account_create, name="account_create"),
    path("accounts/<int:account_id>/edit/", views.account_edit, name="account_edit"),
    path("accounts/<int:account_id>/delete/", views.account_delete, name="account_delete"),
]
