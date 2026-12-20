import json
import logging
import pathlib
import random
import re
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone

from .forms import SignUpForm
from .models import Booking, Property, Review, Room, User

logger = logging.getLogger(__name__)


def _load_room_map():
    map_path = pathlib.Path('media/hostel_rooms/room_map.json')
    if map_path.exists():
        try:
            return json.loads(map_path.read_text(encoding='utf-8'))
        except Exception:
            return {}
    return {}


def _luxury_hotel_photos():
    lux_dir = pathlib.Path('media/luxury_hotels')
    if lux_dir.exists():
        files = sorted(
            [p.name for p in lux_dir.iterdir() if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}]
        )
        if files:
            return [f'/media/luxury_hotels/{name}' for name in files]
    return [
        'https://images.unsplash.com/photo-1611892440504-42a792e24d32?auto=format&fit=crop&w=1200&q=80',
    ]


def _format_whatsapp_number(raw_phone: str) -> str:
    cleaned = re.sub(r'[^\d+]', '', (raw_phone or '').strip())
    if cleaned.startswith('03') and len(cleaned) == 11:
        cleaned = f'+92{cleaned[1:]}'
    elif cleaned.startswith('92') and len(cleaned) == 12:
        cleaned = f'+{cleaned}'
    return f'whatsapp:{cleaned}'


def _send_booking_whatsapp(booking_id: int) -> None:
    """Dispatch Twilio WhatsApp confirmation to both student and hostel manager."""
    sid = getattr(settings, 'TWILIO_ACCOUNT_SID', '')
    token = getattr(settings, 'TWILIO_AUTH_TOKEN', '')
    sender = getattr(settings, 'TWILIO_WHATSAPP_FROM', 'whatsapp:+14155238886')
    if not (sid and token):
        logger.warning('Twilio credentials missing; skipping WhatsApp for booking %s', booking_id)
        return

    try:
        from twilio.base.exceptions import TwilioRestException
        from twilio.rest import Client
    except ImportError:
        logger.error('twilio package not installed. Run: pip install twilio')
        return

    booking = (
        Booking.objects.select_related('guest', 'room', 'room__property', 'room__property__owner')
        .filter(pk=booking_id, status='Confirmed')
        .first()
    )
    if not booking:
        return

    prop = booking.room.property
    ref = str(booking.booking_uuid)[:8].upper()
    prefs = ' · '.join([
        booking.university_name or 'Not specified',
        booking.department or 'General',
        booking.study_habit or 'Flexible',
    ])
    discount_line = (
        f'\nReferral Discount (20%): -PKR {booking.discount_amount:,.0f}'
        if booking.referral_discount_applied and booking.discount_amount > 0
        else ''
    )

    student_body = (
        f'FindMe.Room Booking Confirmed ({ref})\n'
        f'Hi {booking.guest.full_name or booking.guest.username}, your seat is reserved.\n'
        f'Property: {prop.title} ({prop.sector})\n'
        f'Room: {booking.room.room_type} ({booking.room.get_seater_type_display()})\n'
        f'Stay: {booking.check_in} to {booking.check_out} · {booking.units_booked} seat(s){discount_line}\n'
        f'Total Paid: PKR {booking.total_price:,.0f}\n'
        f'Roommate Prefs: {prefs}\n'
        f'Manager: {prop.owner.full_name} ({prop.whatsapp_contact})'
    )

    manager_body = (
        f'New Seat Booking — {ref}\n'
        f'Student: {booking.guest.full_name or booking.guest.username} ({booking.guest.phone})\n'
        f'Property: {prop.title} ({prop.sector})\n'
        f'Room: {booking.room.room_type} ({booking.room.get_seater_type_display()})\n'
        f'Stay: {booking.check_in} to {booking.check_out} · {booking.units_booked} seat(s)\n'
        f'Total: PKR {booking.total_price:,.0f}\n'
        f'Roommate Prefs: {prefs}'
    )

    client = Client(sid, token)
    student_sid = ''
    manager_sid = ''

    if booking.guest.phone:
        try:
            student_sid = client.messages.create(
                from_=sender,
                to=_format_whatsapp_number(booking.guest.phone),
                body=student_body,
            ).sid
        except TwilioRestException as exc:
            logger.error('Student WhatsApp failed (%s): %s', ref, exc)

    if prop.whatsapp_contact:
        try:
            manager_sid = client.messages.create(
                from_=sender,
                to=_format_whatsapp_number(prop.whatsapp_contact),
                body=manager_body,
            ).sid
        except TwilioRestException as exc:
            logger.error('Manager WhatsApp failed (%s): %s', ref, exc)

    Booking.objects.filter(pk=booking.pk).update(
        whatsapp_student_sid=student_sid,
        whatsapp_manager_sid=manager_sid,
        whatsapp_notified=bool(student_sid and manager_sid),
    )


def _restore_seats_if_holding(booking: Booking) -> None:
    if 'Hostel' in booking.room.property.category:
        Room.objects.filter(
            pk=booking.room_id,
            available_seats__lte=F('total_seats') - booking.units_booked,
        ).update(available_seats=F('available_seats') + booking.units_booked)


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
        properties = properties.filter(has_mess=True, category__icontains='Hostel')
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
    is_hostel = 'Hostel' in prop.category
    today = timezone.localdate()
    room_map = _load_room_map()
    hotel_photos = _luxury_hotel_photos()

    if request.method == 'POST' and request.POST.get('action') == 'book':
        if not request.user.is_authenticated:
            messages.error(request, 'Please log in first to book a room.')
            return redirect('login')

        room = get_object_or_404(Room, pk=request.POST.get('room_id'), property=prop)
        try:
            units = int(request.POST.get('units_booked') or 1)
        except ValueError:
            messages.error(request, 'Please enter a valid number of rooms/beds.')
            return redirect('property_detail', pk=prop.pk)

        if units < 1:
            messages.error(request, 'Please select at least 1 unit/bed.')
            return redirect('property_detail', pk=prop.pk)

        include_mess = is_hostel and (request.POST.get('include_mess') == '1')
        promo = request.POST.get('promo_code', '').strip().upper()
        university_name = request.POST.get('university_name', '').strip()
        department = request.POST.get('department', '').strip()
        study_habit = request.POST.get('study_habit', '').strip()
        if study_habit not in ('Early Bird', 'Night Owl', 'Flexible'):
            study_habit = ''

        if is_hostel:
            try:
                months = max(1, int(request.POST.get('months', 1)))
            except ValueError:
                months = 1

            rooms_available = min(room.available_seats, room.total_seats)
            if units > rooms_available:
                messages.error(request, f'Only {rooms_available} seat(s) available in {room.room_type}.')
                return redirect('property_detail', pk=prop.pk)

            unit_rate = room.effective_price_per_seat
            monthly_rate = unit_rate + (room.mess_addon_price if include_mess else Decimal('0'))
            security_advance = unit_rate * Decimal(units)
            rent_subtotal = monthly_rate * Decimal(units) * Decimal(months)
            discount = (rent_subtotal * Decimal('0.10')) if promo == 'STUDENT10' else Decimal('0')
            total = (rent_subtotal - discount) + security_advance

            raw_ci = (request.POST.get('check_in') or '').strip()
            check_in = today
            if raw_ci:
                try:
                    check_in = datetime.strptime(raw_ci, '%Y-%m-%d').date()
                except ValueError:
                    check_in = today
            check_out = check_in + timedelta(days=30 * months)
        else:
            try:
                check_in = datetime.strptime(request.POST.get('check_in', ''), '%Y-%m-%d').date()
                check_out = datetime.strptime(request.POST.get('check_out', ''), '%Y-%m-%d').date()
            except ValueError:
                messages.error(request, 'Please enter valid check-in and check-out dates.')
                return redirect('property_detail', pk=prop.pk)

            if check_in < today or check_out <= check_in:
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
                    remaining = max(0, room.total_capacity - booked)
                    messages.error(
                        request,
                        f'This room ({room.room_type}) is currently full or has only {remaining} unit(s) left on {day.strftime("%b %d")}.'
                    )
                    return redirect('property_detail', pk=prop.pk)

            weekend_nights = sum(
                1 for offset in range(nights)
                if (check_in + timedelta(days=offset)).weekday() in (4, 5)
            )
            weekday_nights = nights - weekend_nights
            night_total = (
                room.base_price * Decimal(weekday_nights)
                + room.base_price * Decimal('1.15') * Decimal(weekend_nights)
            )
            subtotal = night_total * Decimal(units)

            discount_rate = Decimal('0')
            if nights >= 7:
                discount_rate += Decimal('0.10')
            if promo == 'WEDDING-20':
                discount_rate += Decimal('0.20')
            elif units >= 3:
                discount_rate += Decimal('0.15')
            elif promo == 'STUDENT10':
                discount_rate += Decimal('0.10')

            discount = (subtotal * discount_rate).quantize(Decimal('0.01'))
            total = subtotal - discount

        with transaction.atomic():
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
                university_name=university_name,
                department=department,
                study_habit=study_habit,
            )
        return redirect('payment_checkout', booking_id=booking.id)

    fallback_names = [f'hostel_room_{i}.jpeg' for i in range(1, 6)]
    default_hostel_photos = []
    for fname in fallback_names:
        try:
            default_hostel_photos.append(static(f'hostel_rooms/{fname}'))
        except Exception:
            default_hostel_photos.append(f'/static/hostel_rooms/{fname}')

    rooms_qs = list(prop.rooms.all())
    room_ids = [r.id for r in rooms_qs]
    bookings_by_room = {rid: [] for rid in room_ids}
    if room_ids:
        for b in Booking.objects.filter(room_id__in=room_ids).exclude(status='Cancelled').values(
            'room_id', 'check_in', 'check_out', 'units_booked'
        ):
            bookings_by_room[b['room_id']].append(b)

    room_data = []
    for idx, room in enumerate(rooms_qs):
        r_bookings = bookings_by_room.get(room.id, [])
        active_booked = sum((b['units_booked'] or 0) for b in r_bookings if b['check_out'] >= today)

        calendar = []
        if is_hostel:
            rooms_available = min(room.available_seats, room.total_seats)
            roommates = list(room.get_privacy_safe_roommates())
            mapped = room_map.get(str(room.id), '')
            photo_url = mapped if mapped else (default_hostel_photos[idx % len(default_hostel_photos)] if default_hostel_photos else '')
        else:
            rooms_available = max(0, room.total_capacity - active_booked)
            roommates = []
            for offset in range(14):
                day = today + timedelta(days=offset)
                booked = sum((b['units_booked'] or 0) for b in r_bookings if b['check_in'] <= day < b['check_out'])
                available = max(0, room.total_capacity - booked)
                calendar.append({
                    'date': day,
                    'available': available,
                    'is_full': available == 0,
                })
            photo_url = hotel_photos[idx % len(hotel_photos)] if hotel_photos else (default_hostel_photos[idx % len(default_hostel_photos)] if default_hostel_photos else '')

        room_data.append({
            'room': room,
            'photo_url': photo_url,
            'rooms_available': rooms_available,
            'security_advance': room.effective_price_per_seat if is_hostel else room.base_price,
            'calendar': calendar,
            'roommates': roommates,
            'open_beds_range': range(rooms_available),
        })

    eligible_booking = None
    if request.user.is_authenticated:
        eligible_booking = Booking.objects.filter(
            guest=request.user,
            room__property=prop,
            status='Checked-Out',
            review__isnull=True,
        ).first()

    if request.method == 'POST' and request.POST.get('action') == 'review' and eligible_booking:
        try:
            rating = int(request.POST.get('rating', 5))
        except ValueError:
            rating = 0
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
        'is_hostel': is_hostel,
        'room_data': room_data,
        'reviews': reviews,
        'eligible_booking': eligible_booking,
        'today': today.isoformat(),
        'tomorrow': (today + timedelta(days=1)).isoformat(),
    })


@login_required
def payment_checkout(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related('room', 'room__property'),
        pk=booking_id,
        guest=request.user,
    )
    if booking.status == 'Confirmed':
        return redirect('dashboard')

    nights = max(1, (booking.check_out - booking.check_in).days)
    is_hostel = 'Hostel' in booking.room.property.category

    discount_eligible = request.user.has_referral_discount and not booking.referral_discount_applied
    referral_discount = (
        (booking.total_price * Decimal('0.20')).quantize(Decimal('0.01'))
        if discount_eligible else Decimal('0.00')
    )
    final_total = booking.total_price - referral_discount

    if request.method == 'POST':
        action = request.POST.get('action', 'pay')
        if action == 'cancel_payment':
            booking.status = 'Cancelled'
            booking.save(update_fields=['status'])
            messages.info(request, 'Checkout cancelled and room hold released.')
            return redirect('property_detail', pk=booking.room.property.pk)

        method = request.POST.get('payment_method', 'Easypaisa').strip()
        account_holder = request.POST.get('account_holder', '').strip()
        phone = request.POST.get('phone', '').strip()
        account_ref = request.POST.get('account_ref', '').strip() or phone

        err_ctx = {
            'booking': booking,
            'nights': nights,
            'is_hostel': is_hostel,
            'discount_eligible': discount_eligible,
            'referral_discount': referral_discount,
            'final_total': final_total,
            'form_data': {
                'payment_method': method,
                'account_holder': account_holder,
                'phone': phone or account_ref,
                'account_ref': account_ref,
            },
        }

        if not account_holder or len(account_holder) < 2 or not re.fullmatch(r"[A-Za-z .'-]+", account_holder):
            messages.error(request, 'Invalid Account Holder Name: enter at least 2 letters using only alphabetic characters and spaces.')
            return render(request, 'core/payment.html', err_ctx)

        digits_only = re.sub(r'[\s-]', '', phone or account_ref)
        valid_pk_phone = bool(re.fullmatch(r'(?:\+92|0)?3\d{9}', digits_only))
        valid_card_or_acct = bool(re.fullmatch(r'\d{10,19}', digits_only))
        if not digits_only or not (valid_pk_phone or valid_card_or_acct):
            messages.error(request, 'Invalid Phone / Account Number: enter a valid mobile number (e.g. 03001234567 or +923001234567) or 10-19 digit account/card number.')
            return render(request, 'core/payment.html', err_ctx)

        with transaction.atomic():
            locked_booking = Booking.objects.select_for_update().get(pk=booking.pk, guest=request.user)
            if locked_booking.status == 'Confirmed':
                return redirect('dashboard')

            locked_room = Room.objects.select_for_update().get(pk=locked_booking.room_id)
            if is_hostel and locked_room.available_seats < locked_booking.units_booked:
                messages.error(request, f'Sorry, only {locked_room.available_seats} seat(s) left in {locked_room.room_type}.')
                return redirect('property_detail', pk=locked_room.property_id)

            locked_user = User.objects.select_for_update().get(pk=request.user.pk)
            if locked_user.has_referral_discount and not locked_booking.referral_discount_applied:
                applied_disc = (locked_booking.total_price * Decimal('0.20')).quantize(Decimal('0.01'))
                locked_booking.discount_amount += applied_disc
                locked_booking.total_price -= applied_disc
                locked_booking.referral_discount_applied = True
                if not locked_booking.promo_code:
                    locked_booking.promo_code = 'REFERRAL20'
                User.objects.filter(pk=locked_user.pk).update(
                    referral_discounts_redeemed=F('referral_discounts_redeemed') + 1
                )

            if valid_pk_phone and not locked_user.phone:
                User.objects.filter(pk=locked_user.pk).update(phone=digits_only)

            locked_booking.status = 'Confirmed'
            locked_booking.save()

            if is_hostel:
                Room.objects.filter(pk=locked_room.pk).update(
                    available_seats=F('available_seats') - locked_booking.units_booked
                )

            transaction.on_commit(lambda: _send_booking_whatsapp(locked_booking.pk))

        prefix = {'Easypaisa': 'EP', 'JazzCash': 'JC', 'SadaPay / NayaPay': 'SP', 'Visa / Mastercard': 'CC'}.get(method, 'FM')
        txn_id = f'TXN-{prefix}-{random.randint(100000, 999999)}'
        messages.success(
            request,
            f'Demo Payment Approved via {method}! Receipt: {txn_id} | Ref: {str(locked_booking.booking_uuid)[:8].upper()} | Paid: PKR {locked_booking.total_price:.0f} (WhatsApp confirmations sent)'
        )
        return redirect('dashboard')

    return render(request, 'core/payment.html', {
        'booking': booking,
        'nights': nights,
        'is_hostel': is_hostel,
        'discount_eligible': discount_eligible,
        'referral_discount': referral_discount,
        'final_total': final_total,
    })


@login_required
def dashboard(request):
    if request.method == 'POST':
        with transaction.atomic():
            booking = get_object_or_404(
                Booking.objects.select_for_update().select_related('room__property'),
                pk=request.POST.get('booking_id'),
            )
            new_status = request.POST.get('status')
            if request.user == booking.guest and new_status == 'Cancelled' and booking.status in ['Confirmed', 'Pending Payment']:
                was_paid = booking.status == 'Confirmed'
                booking.status = 'Cancelled'
                booking.refund_amount = (booking.total_price * Decimal('0.80')) if was_paid else Decimal('0')
                booking.save(update_fields=['status', 'refund_amount'])
                if was_paid:
                    _restore_seats_if_holding(booking)
                    messages.info(request, f'Booking cancelled. 80% sandbox refund (PKR {booking.refund_amount:.0f}) processed.')
                else:
                    messages.info(request, 'Unpaid booking hold cancelled.')
            elif request.user == booking.room.property.owner and new_status in ['Checked-In', 'Checked-Out', 'Cancelled']:
                was_holding = booking.status in ('Confirmed', 'Checked-In')
                booking.status = new_status
                booking.save(update_fields=['status'])
                if new_status == 'Cancelled' and was_holding:
                    _restore_seats_if_holding(booking)
                messages.success(request, f'Booking status updated to {new_status}.')
        return redirect('dashboard')

    my_bookings = Booking.objects.filter(guest=request.user).select_related('room', 'room__property').order_by('-id')
    owner_properties = Property.objects.filter(owner=request.user).prefetch_related('rooms')
    owner_bookings = Booking.objects.filter(room__property__owner=request.user).select_related('guest', 'room', 'room__property').order_by('-id')

    referral_url = f"{request.build_absolute_uri(reverse('signup'))}?ref={request.user.referral_code}"
    referral_progress = request.user.referral_progress
    referral_target = 5
    referred_users = request.user.referrals.all().order_by('-date_joined')
    confirmed_user_ids = set(
        Booking.objects.filter(
            guest_id__in=referred_users.values_list('id', flat=True),
            status__in=['Confirmed', 'Checked-In', 'Checked-Out'],
        ).values_list('guest_id', flat=True)
    )

    return render(request, 'core/dashboard.html', {
        'my_bookings': my_bookings,
        'owner_properties': owner_properties,
        'owner_bookings': owner_bookings,
        'referral_url': referral_url,
        'referral_progress': referral_progress,
        'referral_target': referral_target,
        'progress_percent': int((referral_progress / referral_target) * 100),
        'discount_available': request.user.has_referral_discount,
        'referred_users': referred_users,
        'confirmed_user_ids': confirmed_user_ids,
    })


def signup_view(request):
    ref_code = request.GET.get('ref', '').strip().upper()
    if ref_code:
        request.session['pending_ref_code'] = ref_code
    else:
        ref_code = request.session.get('pending_ref_code', '')

    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                user = form.save()
                code = (form.cleaned_data.get('referral_code') or ref_code).strip().upper()
                if code:
                    referrer = User.objects.filter(referral_code=code).first()
                    if referrer and referrer.pk != user.pk:
                        user.referred_by = referrer
                        user.save(update_fields=['referred_by'])
            request.session.pop('pending_ref_code', None)
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            messages.success(request, f'Welcome to FindMe.Room, {user.full_name or user.username}!')
            return redirect('home')

    else:
        form = SignUpForm(initial={'referral_code': ref_code})
    return render(request, 'core/signup.html', {'form': form, 'ref_code': ref_code})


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


def _calculate_refund(booking):
    if booking.status != 'Confirmed':
        return Decimal('0.00'), 0
    check_in_dt = timezone.make_aware(
        datetime.combine(booking.check_in, datetime.min.time()),
        timezone.get_current_timezone(),
    )
    hours_left = (check_in_dt - timezone.now()).total_seconds() / 3600.0
    if hours_left >= 48:
        pct = 100
    elif hours_left >= 24:
        pct = 50
    else:
        pct = 0
    refund = (booking.total_price * Decimal(pct) / Decimal('100')).quantize(Decimal('0.01'))
    return refund, pct


@login_required
def cancel_booking(request, booking_id):
    booking = get_object_or_404(Booking, pk=booking_id, guest=request.user)
    if booking.status == 'Cancelled':
        messages.info(request, 'This booking is already cancelled.')
        return redirect('dashboard')
    refund_amount, refund_pct = _calculate_refund(booking)
    if request.method == 'POST':
        with transaction.atomic():
            locked = Booking.objects.select_for_update().select_related('room__property').get(
                pk=booking_id, guest=request.user
            )
            if locked.status != 'Cancelled':
                was_holding = locked.status in ('Confirmed', 'Checked-In')
                locked.status = 'Cancelled'
                locked.refund_amount = refund_amount
                locked.save(update_fields=['status', 'refund_amount'])
                if was_holding:
                    _restore_seats_if_holding(locked)
        messages.info(request, f'Booking cancelled. {refund_pct}% refund (PKR {refund_amount:.0f}) recorded.')
        return redirect('dashboard')
    return render(request, 'core/cancel_booking.html', {
        'booking': booking,
        'refund_amount': refund_amount,
        'refund_pct': refund_pct,
    })


@login_required
def booking_voucher_pdf(request, booking_id):
    from io import BytesIO
    import qrcode
    from django.http import HttpResponse
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    booking = get_object_or_404(
        Booking.objects.select_related('guest', 'room', 'room__property'),
        pk=booking_id,
    )
    if request.user != booking.guest and request.user != booking.room.property.owner and getattr(request.user, 'role', '') != 'Admin':
        messages.error(request, 'You do not have permission to download this voucher.')
        return redirect('dashboard')

    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(str(booking.booking_uuid))
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color='#0f2926', back_color='#ffffff')
    qr_buf = BytesIO()
    qr_img.save(qr_buf, format='PNG')
    qr_buf.seek(0)

    pdf_buf = BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=A4)
    w, h = A4

    dark_bg = colors.HexColor('#0f2926')
    teal = colors.HexColor('#14b8a6')
    teal_soft = colors.HexColor('#e6f7f5')
    slate = colors.HexColor('#475569')
    ink = colors.HexColor('#0f172a')
    border_col = colors.HexColor('#cbd5e1')

    card_x, card_y, card_w, card_h = 42, h - 430, w - 84, 380
    c.setFillColor(colors.white)
    c.setStrokeColor(border_col)
    c.setLineWidth(1.2)
    c.roundRect(card_x, card_y, card_w, card_h, 16, fill=1, stroke=1)

    banner_h = 82
    c.setFillColor(dark_bg)
    c.roundRect(card_x, card_y + card_h - banner_h, card_w, banner_h, 16, fill=1, stroke=0)
    c.rect(card_x, card_y + card_h - banner_h, card_w, 20, fill=1, stroke=0)

    c.setFillColor(teal)
    c.setFont('Helvetica-Bold', 20)
    c.drawString(card_x + 24, card_y + card_h - 36, 'FindMe.Room')
    c.setFillColor(colors.white)
    c.setFont('Helvetica', 10)
    c.drawString(card_x + 24, card_y + card_h - 54, 'OFFICIAL STAY PASS  |  PACK YOUR BAGS!')

    pill_w, pill_h = 112, 26
    pill_x = card_x + card_w - pill_w - 22
    pill_y = card_y + card_h - 50
    c.setFillColor(teal)
    c.roundRect(pill_x, pill_y, pill_w, pill_h, 13, fill=1, stroke=0)
    c.setFillColor(dark_bg)
    c.setFont('Helvetica-Bold', 10)
    c.drawCentredString(pill_x + pill_w / 2, pill_y + 9, booking.status.upper())

    stub_x = card_x + card_w - 175
    c.saveState()
    c.setStrokeColor(border_col)
    c.setDash(4, 4)
    c.line(stub_x, card_y + 16, stub_x, card_y + card_h - banner_h - 14)
    c.restoreState()

    lx = card_x + 24
    cy = card_y + card_h - banner_h - 30
    c.setFillColor(slate)
    c.setFont('Helvetica-Bold', 8)
    c.drawString(lx, cy, 'STAY DESTINATION')
    cy -= 18
    c.setFillColor(ink)
    c.setFont('Helvetica-Bold', 14)
    c.drawString(lx, cy, f'{booking.room.property.title}')
    cy -= 16
    c.setFillColor(slate)
    c.setFont('Helvetica', 10)
    c.drawString(lx, cy, f'{booking.room.room_type}  ({booking.room.property.category})')

    cy -= 28
    c.setFillColor(slate)
    c.setFont('Helvetica-Bold', 8)
    c.drawString(lx, cy, 'GUEST')
    c.drawString(lx + 175, cy, 'UNITS & PROMO')
    cy -= 15
    c.setFillColor(ink)
    c.setFont('Helvetica-Bold', 10)
    guest_label = booking.guest.full_name or booking.guest.username
    c.drawString(lx, cy, f'{guest_label}')
    c.drawString(lx + 175, cy, f'{booking.units_booked} Unit(s)  |  -PKR {booking.discount_amount:.0f}')
    cy -= 13
    c.setFillColor(slate)
    c.setFont('Helvetica', 9)
    c.drawString(lx, cy, f'{booking.guest.email}')

    cy -= 38
    box_w = stub_x - lx - 20
    c.setFillColor(teal_soft)
    c.roundRect(lx, cy - 10, box_w, 38, 8, fill=1, stroke=0)
    c.setFillColor(slate)
    c.setFont('Helvetica-Bold', 8)
    c.drawString(lx + 12, cy + 16, 'CHECK-IN')
    c.drawString(lx + box_w / 2 + 8, cy + 16, 'CHECK-OUT')
    c.setFillColor(dark_bg)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(lx + 12, cy + 1, str(booking.check_in))
    c.drawString(lx + box_w / 2 + 8, cy + 1, str(booking.check_out))

    cy -= 48
    c.setFillColor(dark_bg)
    c.roundRect(lx, cy - 8, box_w, 34, 8, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont('Helvetica-Bold', 10)
    c.drawString(lx + 12, cy + 5, 'TOTAL PAID')
    c.setFillColor(teal)
    c.setFont('Helvetica-Bold', 13)
    c.drawRightString(lx + box_w - 12, cy + 4, f'PKR {booking.total_price:,.0f}')

    sx_center = stub_x + 87
    qy = card_y + card_h - banner_h - 30
    c.setFillColor(slate)
    c.setFont('Helvetica-Bold', 8)
    c.drawCentredString(sx_center, qy, 'SCAN AT CHECK-IN')

    qr_size = 122
    c.drawImage(ImageReader(qr_buf), sx_center - qr_size / 2, qy - qr_size - 12, width=qr_size, height=qr_size)

    c.setFillColor(ink)
    c.setFont('Helvetica-Bold', 9)
    c.drawCentredString(sx_center, qy - qr_size - 28, f'REF #{str(booking.booking_uuid)[:8].upper()}')
    c.setFillColor(slate)
    c.setFont('Helvetica', 7.5)
    c.drawCentredString(sx_center, qy - qr_size - 41, 'Verified FindMe.Room Pass')

    c.setFillColor(slate)
    c.setFont('Helvetica-Oblique', 8.5)
    c.drawString(lx, card_y + 14, f'Full UUID: {booking.booking_uuid}')

    c.showPage()
    c.save()

    pdf_buf.seek(0)
    resp = HttpResponse(pdf_buf.getvalue(), content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="voucher_{str(booking.booking_uuid)[:8]}.pdf"'
    return resp


@login_required
def add_property(request):
    if getattr(request.user, 'role', '') != 'Owner' and not request.user.is_staff:
        messages.error(request, 'Only Property Owners can add listings.')
        return redirect('dashboard')
    if request.method == 'POST':
        category = request.POST.get('category', 'Boys Hostel').strip()
        is_hostel_cat = 'Hostel' in category
        prop = Property.objects.create(
            owner=request.user,
            title=request.POST.get('title', '').strip(),
            city=request.POST.get('city', 'Islamabad').strip() or 'Islamabad',
            sector=request.POST.get('sector', '').strip(),
            nearby_uni=request.POST.get('nearby_uni', '').strip() if is_hostel_cat else '',
            category=category,
            has_warden=bool(request.POST.get('has_warden')) if is_hostel_cat else False,
            has_mess=bool(request.POST.get('has_mess')) if is_hostel_cat else False,
            has_transport=bool(request.POST.get('has_transport')) if is_hostel_cat else False,
            manager_whatsapp=request.POST.get('manager_whatsapp', '').strip(),
            is_approved=False,
        )
        messages.success(request, f'Property "{prop.title}" submitted for Admin approval.')
        return redirect('dashboard')
    return render(request, 'core/add_property.html')


@login_required
def add_room(request):
    if getattr(request.user, 'role', '') != 'Owner' and not request.user.is_staff:
        messages.error(request, 'Only Property Owners can add rooms.')
        return redirect('dashboard')
    owner_props = Property.objects.filter(owner=request.user)
    if request.method == 'POST':
        prop = get_object_or_404(Property, pk=request.POST.get('property_id'), owner=request.user)
        is_hostel_cat = 'Hostel' in prop.category
        mess_price = Decimal(request.POST.get('mess_addon_price') or '0') if is_hostel_cat else Decimal('0')
        total_cap = max(1, int(request.POST.get('total_capacity') or 1))
        seater = int(request.POST.get('seater_type') or min(total_cap, 4))
        if seater not in (1, 2, 3, 4):
            seater = 1
        base_price = Decimal(request.POST.get('base_price') or '0')
        price_per_seat = Decimal(request.POST.get('price_per_seat') or str(base_price))

        Room.objects.create(
            property=prop,
            room_type=request.POST.get('room_type', '').strip(),
            booking_mode=request.POST.get('booking_mode', 'Whole Room').strip(),
            total_capacity=total_cap,
            base_price=base_price,
            price_per_seat=price_per_seat,
            mess_addon_price=mess_price,
            image=request.FILES.get('image'),
            seater_type=seater,
            total_seats=total_cap,
            available_seats=total_cap,
        )
        messages.success(request, f'Room added to {prop.title}.')
        return redirect('dashboard')
    return render(request, 'core/add_room.html', {'properties': owner_props})


@login_required
def admin_approve_property(request, pk):
    if getattr(request.user, 'role', '') != 'Admin' and not request.user.is_superuser:
        messages.error(request, 'Admin access required.')
        return redirect('dashboard')
    prop = get_object_or_404(Property, pk=pk)
    prop.is_approved = True
    prop.save(update_fields=['is_approved'])
    if prop.category == 'Girls Hostel' and prop.owner:
        prop.owner.is_verified = True
        prop.owner.save(update_fields=['is_verified'])
    messages.success(
        request,
        f'Approved "{prop.title}"' + (' and verified Girls Hostel owner.' if prop.category == 'Girls Hostel' else '.')
    )
    return redirect('dashboard')