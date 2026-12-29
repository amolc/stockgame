from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path('admin/', admin.site.urls),
    path('superadmin/', include('superadmin.urls')),
    path('', include('trading.urls')),
]

handler404 = 'trading.content_views.custom_404'
