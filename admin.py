from django.contrib import admin

#from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Booking, Property, Review, Room, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = ('username', 'email', 'full_name', 'role', 'is_verified')
    fieldsets = UserAdmin.fieldsets + (
        ('FindMe.Room Details', {
            'fields': ('full_name', 'phone', 'role', 'guardian_phone', 'is_verified')
        }),
    )


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'sector', 'owner', 'is_approved')
    list_filter = ('category', 'is_approved', 'has_warden', 'has_mess', 'has_transport')


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ('property', 'room_type', 'booking_mode', 'total_capacity', 'base_price')


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ('booking_uuid', 'guest', 'room', 'check_in', 'check_out', 'status', 'total_price')
    list_filter = ('status',)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('property', 'guest', 'rating', 'created_at') 
