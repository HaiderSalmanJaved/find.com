import builtins
import secrets
import uuid
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import CheckConstraint, F, Q, Sum


def generate_referral_code():
    return f"FMR-{secrets.token_hex(3).upper()}"


class User(AbstractUser):
    ROLE_CHOICES = [
        ('Guest', 'Guest'),
        ('Owner', 'Owner'),
        ('Admin', 'Admin'),
    ]
    full_name = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=20, blank=True)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='Guest')
    guardian_phone = models.CharField(max_length=20, blank=True)
    is_verified = models.BooleanField(default=False)

    referral_code = models.CharField(
        max_length=20, unique=True, null=True, blank=True, db_index=True
    )
    referred_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referrals',
    )
    referral_discounts_redeemed = models.PositiveIntegerField(default=0)

    def save(self, *args, **kwargs):
        if not self.referral_code:
            code = generate_referral_code()
            while User.objects.filter(referral_code=code).exists():
                code = generate_referral_code()
            self.referral_code = code
        super().save(*args, **kwargs)

    @property
    def qualified_referral_count(self):
        return (
            self.referrals.filter(bookings__status__in=['Confirmed', 'Checked-In', 'Checked-Out'])
            .distinct()
            .count()
        )

    @property
    def referral_progress(self):
        used = self.referral_discounts_redeemed * 5
        return max(0, min(self.qualified_referral_count - used, 5))

    @property
    def has_referral_discount(self):
        used = self.referral_discounts_redeemed * 5
        return (self.qualified_referral_count - used) >= 5

    def __str__(self):
        return f"{self.username} ({self.role})"


class Property(models.Model):
    CATEGORY_CHOICES = [
        ('Hotel', 'Hotel'),
        ('Boys Hostel', 'Boys Hostel'),
        ('Girls Hostel', 'Girls Hostel'),
    ]
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='properties')
    title = models.CharField(max_length=200)
    city = models.CharField(max_length=100, default='Islamabad')
    sector = models.CharField(max_length=100)
    nearby_uni = models.CharField(max_length=150, blank=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    has_warden = models.BooleanField(default=False)
    has_mess = models.BooleanField(default=False)
    has_transport = models.BooleanField(default=False)
    is_approved = models.BooleanField(default=False)
    manager_whatsapp = models.CharField(max_length=20, blank=True)

    @property
    def whatsapp_contact(self):
        return self.manager_whatsapp or self.owner.phone

    def __str__(self):
        return f"{self.title} - {self.sector}"


class Room(models.Model):
    BOOKING_MODE_CHOICES = [
        ('Whole Room', 'Whole Room'),
        ('Per Bed', 'Per Bed'),
    ]
    SEATER_CHOICES = [
        (1, '1-Seater'),
        (2, '2-Seater'),
        (3, '3-Seater'),
        (4, '4-Seater'),
    ]
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='rooms')
    room_type = models.CharField(max_length=100)
    booking_mode = models.CharField(max_length=20, choices=BOOKING_MODE_CHOICES)
    total_capacity = models.PositiveIntegerField(default=1)
    base_price = models.DecimalField(max_digits=10, decimal_places=2)
    price_per_seat = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    mess_addon_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    image = models.ImageField(upload_to='room_images/', blank=True, null=True)

    seater_type = models.PositiveSmallIntegerField(choices=SEATER_CHOICES, default=1)
    total_seats = models.PositiveIntegerField(default=1)
    available_seats = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=Q(available_seats__lte=F('total_seats')),
                name='room_available_lte_total_seats',
            ),
        ]

    @builtins.property
    def occupied_seats(self):
        active = self.bookings.filter(status__in=['Confirmed', 'Checked-In']).aggregate(
            total=Sum('units_booked')
        )['total']
        return active or 0

    @builtins.property
    def available_seats_dynamic(self):
        return max(0, self.total_capacity - self.occupied_seats)

    @builtins.property
    def price_unit(self):
        return 'night' if self.property.category == 'Hotel' else 'month'

    @builtins.property
    def effective_price_per_seat(self):
        return self.price_per_seat if self.price_per_seat is not None else self.base_price

    @builtins.property
    def is_hostel(self):
        return self.property.category in ('Boys Hostel', 'Girls Hostel')

    def occupied_seats_between(self, check_in, check_out):
        total = self.bookings.filter(
            status__in=['Confirmed', 'Checked-In'],
            check_in__lt=check_out,
            check_out__gt=check_in,
        ).aggregate(total=Sum('units_booked'))['total']
        return total or 0

    def available_seats_between(self, check_in, check_out):
        return max(0, self.total_capacity - self.occupied_seats_between(check_in, check_out))

    def get_privacy_safe_roommates(self):
        return (
            self.bookings.filter(status__in=['Confirmed', 'Checked-In'])
            .order_by('id')
            .values('university_name', 'department', 'study_habit', 'units_booked')
        )

    def get_roommate_previews(self):
        return self.get_privacy_safe_roommates()

    def __str__(self):
        return f"{self.property.title} - {self.room_type}"


class Booking(models.Model):
    STATUS_CHOICES = [
        ('Pending Payment', 'Pending Payment'),
        ('Confirmed', 'Confirmed'),
        ('Checked-In', 'Checked-In'),
        ('Checked-Out', 'Checked-Out'),
        ('Cancelled', 'Cancelled'),
    ]
    STUDY_HABIT_CHOICES = [
        ('Early Bird', 'Early Bird'),
        ('Night Owl', 'Night Owl'),
        ('Flexible', 'Flexible'),
    ]
    booking_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    guest = models.ForeignKey(User, on_delete=models.CASCADE, related_name='bookings')
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name='bookings')
    check_in = models.DateField()
    check_out = models.DateField()
    units_booked = models.PositiveIntegerField(default=1)
    promo_code = models.CharField(max_length=30, blank=True)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_price = models.DecimalField(max_digits=10, decimal_places=2)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Confirmed')

    university_name = models.CharField(max_length=150, blank=True)
    department = models.CharField(max_length=150, blank=True)
    study_habit = models.CharField(
        max_length=20, choices=STUDY_HABIT_CHOICES, blank=True
    )

    referral_discount_applied = models.BooleanField(default=False)
    whatsapp_notified = models.BooleanField(default=False)
    whatsapp_student_sid = models.CharField(max_length=64, blank=True)
    whatsapp_manager_sid = models.CharField(max_length=64, blank=True)

    def __str__(self):
        return f"Booking {self.booking_uuid} ({self.status})"


class Review(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name='review')
    guest = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reviews')
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='reviews')
    rating = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.property.title} - {self.rating}/5"