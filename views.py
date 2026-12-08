from datetime import timedelta
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from .forms import SignUpForm
from .models import Booking, Property, Review


def home(request):
    properties = Property.objects.filter(is_approved=True)

    query = request.GET.get('q', '').strip()
    category = request.GET.get('category', '').strip()
    warden = request.GET.get('warden')
    mess = request.GET.get('mess')
    transport = request.GET.get('transport')

    if query:
        properties = properties.filter(
            Q(title__icontains=query)
            | Q(sector__icontains=query)
            | Q(nearby_uni__icontains=query)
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
    room_cards = []

    for room in prop.rooms.all():
        calendar_days = []
        for offset in range(14):
            day = today + timedelta(days=offset)
            booked = (
                room.bookings.exclude(status='Cancelled')
                .filter(check_in__lte=day, check_out__gt=day)
                .aggregate(total=Sum('units_booked'))['total']
                or 0
            )
            available = max(0, room.total_capacity - booked)
            calendar_days.append({
                'date': day,
                'available': available,
                'is_full': available == 0,
            })
        room_cards.append({
            'room': room,
            'calendar_days': calendar_days,
        })

    eligible_booking = None
    if request.user.is_authenticated:
        eligible_booking = (
            Booking.objects.filter(
                guest=request.user,
                room__property=prop,
                status='Checked-Out',
                review__isnull=True,
            )
            .first()
        )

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
        'prop': prop,
        'room_cards': room_cards,
        'reviews': reviews,
        'eligible_booking': eligible_booking,
    })


def signup_view(request):
    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, f"Welcome to FindMe.Room, {user.full_name or user.username}!")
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
            messages.success(request, f"Logged in as {user.username} ({user.role}).")
            return redirect('home')
        messages.error(request, 'Invalid username or password.')
    return render(request, 'core/login.html')


def logout_view(request):
    logout(request)
    messages.info(request, 'You have been logged out.')
    return redirect('home')  