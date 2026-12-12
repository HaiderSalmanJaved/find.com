from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path
from core import views

urlpatterns = [
    path('admin-panel/approve/<int:pk>/', views.admin_approve_property, name='admin_approve_property'),
    path('owner/room/add/', views.add_room, name='add_room'),
    path('owner/property/add/', views.add_property, name='add_property'),
    path('booking/<int:booking_id>/voucher.pdf', views.booking_voucher_pdf, name='booking_voucher_pdf'),
    path('booking/<int:booking_id>/cancel/', views.cancel_booking, name='cancel_booking'),
    path('admin/', admin.site.urls),
    path('', views.home, name='home'),
    path('property/<int:pk>/', views.property_detail, name='property_detail'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('payment/<int:booking_id>/', views.payment_checkout, name='payment_checkout'),
    path('signup/', views.signup_view, name='signup'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
