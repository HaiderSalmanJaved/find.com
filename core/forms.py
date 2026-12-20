from django import forms
from django.contrib.auth.forms import UserCreationForm
from .models import User


class SignUpForm(UserCreationForm):
    ROLE_CHOICES = [
        ('Guest', 'Guest (Student / Traveler)'),
        ('Owner', 'Property Owner (Hotel / Hostel)'),
    ]
    role = forms.ChoiceField(
        choices=ROLE_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    referral_code = forms.CharField(
        max_length=20,
        required=False,
        label='Referral Code (Optional)',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g., FMR-A1B2C3',
        }),
    )

    class Meta:
        model = User
        fields = ['username', 'full_name', 'email', 'phone', 'role', 'guardian_phone']
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control'}),
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '03XX-XXXXXXX'}),
            'guardian_phone': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Optional (recommended for hostel students)',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['password1'].widget.attrs['class'] = 'form-control'
        self.fields['password2'].widget.attrs['class'] = 'form-control'