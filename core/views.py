from datetime import datetime, timedelta
from decimal import Decimal
import random
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from .forms import SignUpForm
from .models import Booking, Property, Review, Room


def home(request):
    properties = Property.objects.filter(is_approved=True)
    query = request.GET.get('q', '').strip()
    category = request.GET.get('category', '').strip()
    warden = request.GET.get('warden')
    mess = request.GET.get('mess')
    transport = request.GET.get('transport')

    if query:
        properties = properties.filter(
            Q(title__icontains=query) | Q(sector__icontains=query) | Q(nearby_uni__icontains=query)
        )
    if category:
        properties = properties.filter(category=category)
    if warden:
        properties = properties.filter(has_warden=True)
    if mess:
        properties = properties.filter(has_mess=True)
    if transport:
        properties = properties.filter(has_transport=True)

    return render(request, 'core/home.html', {
        'properties': properties,
        'query': query,
        'category': category,
        'warden': warden,
        'mess': mess,
        'transport': transport,
    })


def property_detail(request, pk):
    prop = get_object_or_404(Property, pk=pk, is_approved=True)
    today = timezone.localdate()

    if request.method == 'POST' and request.POST.get('action') == 'book':
        if not request.user.is_authenticated:
            messages.error(request, 'Please log in first to book a room.')
            return redirect('login')
        room = get_object_or_404(Room, pk=request.POST.get('room_id'), property=prop)
        try:
            check_in = datetime.strptime(request.POST.get('check_in', ''), '%Y-%m-%d').date()
            check_out = datetime.strptime(request.POST.get('check_out', ''), '%Y-%m-%d').date()
            units = int(request.POST.get('units_booked', 1))
        except ValueError:
            messages.error(request, 'Please enter valid check-in/check-out dates and units.')
            return redirect('property_detail', pk=prop.pk)

        if check_in < today or check_out <= check_in or units < 1:
            messages.error(request, 'Check-out must be after check-in, and dates cannot be in the past.')
            return redirect('property_detail', pk=prop.pk)

        nights = (check_out - check_in).days
        for offset in range(nights):
            day = check_in + timedelta(days=offset)
            booked = (
                room.bookings.exclude(status='Cancelled')
                .filter(check_in__lte=day, check_out__gt=day)
                .aggregate(total=Sum('units_booked'))['total'] or 0
            )
            if booked + units > room.total_capacity:
                messages.error(request, f'Not enough capacity left on {day.strftime("%b %d")}.')
                return redirect('property_detail', pk=prop.pk)

        include_mess = request.POST.get('include_mess') == '1'
        promo = request.POST.get('promo_code', '').strip().upper()
        nightly_rate = room.base_price + (room.mess_addon_price if include_mess else Decimal('0'))
        subtotal = nightly_rate * units * nights
        discount = (subtotal * Decimal('0.10')) if promo == 'STUDENT10' else Decimal('0')
        total = subtotal - discount

        booking = Booking.objects.create(
            guest=request.user,
            room=room,
            check_in=check_in,
            check_out=check_out,
            units_booked=units,
            promo_code=promo if discount > 0 else '',
            discount_amount=discount,
            total_price=total,
            status='Pending Payment',
        )
        return redirect('payment_checkout', booking_id=booking.id)

    room_data = []
    for room in prop.rooms.all():
        calendar = []
        for offset in range(14):
            day = today + timedelta(days=offset)
            booked = (
                room.bookings.exclude(status='Cancelled')
                .filter(check_in__lte=day, check_out__gt=day)
                .aggregate(total=Sum('units_booked'))['total'] or 0
            )
            available = max(0, room.total_capacity - booked)
            calendar.append({
                'date': day,
                'available': available,
                'is_full': available == 0,
            })
        room_data.append({
            'room': room,
            'calendar': calendar,
        })

    eligible_booking = None
    if request.user.is_authenticated:
        eligible_booking = Booking.objects.filter(
            guest=request.user,
            room__property=prop,
            status='Checked-Out',
            review__isnull=True,
        ).first()

    if request.method == 'POST' and eligible_booking:
        rating = int(request.POST.get('rating', 5))
        comment = request.POST.get('comment', '').strip()
        if 1 <= rating <= 5 and comment:
            Review.objects.create(
                booking=eligible_booking,
                guest=request.user,
                property=prop,
                rating=rating,
                comment=comment,
            )
            messages.success(request, 'Thank you! Your verified review has been posted.')
            return redirect('property_detail', pk=prop.pk)
        messages.error(request, 'Please select a rating (1-5) and write a comment.')

    reviews = prop.reviews.all().order_by('-created_at')
    return render(request, 'core/property_detail.html', {
        'property': prop,
        'room_data': room_data,
        'reviews': reviews,
        'eligible_booking': eligible_booking,
        'today': today.isoformat(),
        'tomorrow': (today + timedelta(days=1)).isoformat(),
    })


@login_required
def payment_checkout(request, booking_id):
    booking = get_object_or_404(Booking, pk=booking_id, guest=request.user)
    if booking.status == 'Confirmed':
        return redirect('dashboard')

    if request.method == 'POST':
        action = request.POST.get('action', 'pay')
        if action == 'cancel_payment':
            booking.status = 'Cancelled'
            booking.save()
            messages.info(request, 'Checkout cancelled and room hold released.')
            return redirect('property_detail', pk=booking.room.property.pk)

        method = request.POST.get('payment_method', 'Easypaisa')
        account_ref = request.POST.get('account_ref', '').strip()
        pin = request.POST.get('pin', '').strip()
        if not account_ref or len(pin) < 4:
            messages.error(request, 'Please enter valid demo account/card details and a 4-digit PIN/OTP.')
            return render(request, 'core/payment.html', {'booking': booking})

        prefix = {'Easypaisa': 'EP', 'JazzCash': 'JC', 'SadaPay / NayaPay': 'SP', 'Visa / Mastercard': 'CC'}.get(method, 'FM')
        txn_id = f'TXN-{prefix}-{random.randint(100000, 999999)}'
        booking.status = 'Confirmed'
        booking.save()
        messages.success(
            request,
            f'Demo Payment Approved via {method}! Receipt: {txn_id} | Ref: {str(booking.booking_uuid)[:8].upper()} | Paid: PKR {booking.total_price:.0f} (Sandbox Mode - Rs. 0 deducted)'
        )
        return redirect('dashboard')

    nights = max(1, (booking.check_out - booking.check_in).days)
    return render(request, 'core/payment.html', {'booking': booking, 'nights': nights})


@login_required
def dashboard(request):
    if request.method == 'POST':
        booking = get_object_or_404(Booking, pk=request.POST.get('booking_id'))
        new_status = request.POST.get('status')
        if request.user == booking.guest and new_status == 'Cancelled' and booking.status in ['Confirmed', 'Pending Payment']:
            was_paid = booking.status == 'Confirmed'
            booking.status = 'Cancelled'
            booking.refund_amount = (booking.total_price * Decimal('0.80')) if was_paid else Decimal('0')
            booking.save()
            if was_paid:
                messages.info(request, f'Booking cancelled. 80% sandbox refund (PKR {booking.refund_amount:.0f}) processed.')
            else:
                messages.info(request, 'Unpaid booking hold cancelled.')
        elif request.user == booking.room.property.owner and new_status in ['Checked-In', 'Checked-Out', 'Cancelled']:
            booking.status = new_status
            booking.save()
            messages.success(request, f'Booking status updated to {new_status}.')
        return redirect('dashboard')

    my_bookings = Booking.objects.filter(guest=request.user).select_related('room', 'room__property').order_by('-id')
    owner_properties = Property.objects.filter(owner=request.user).prefetch_related('rooms')
    owner_bookings = Booking.objects.filter(room__property__owner=request.user).select_related('guest', 'room', 'room__property').order_by('-id')

    return render(request, 'core/dashboard.html', {
        'my_bookings': my_bookings,
        'owner_properties': owner_properties,
        'owner_bookings': owner_bookings,
    })


def signup_view(request):
    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, f'Welcome to FindMe.Room, {user.full_name or user.username}!')
            return redirect('home')
    else:
        form = SignUpForm()
    return render(request, 'core/signup.html', {'form': form})


def login_view(request):
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            messages.success(request, f'Logged in as {user.username} ({user.role}).')
            return redirect('home')
        messages.error(request, 'Invalid username or password.')
    return render(request, 'core/login.html')


def logout_view(request):
    logout(request)
    messages.info(request, 'You have been logged out.')
    return redirect('home')
