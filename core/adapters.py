import secrets
import string

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.contrib.auth import get_user_model


def _generate_unique_referral_code(user_model, length=8):
    """Generate a unique uppercase alphanumeric referral code."""
    alphabet = string.ascii_uppercase + string.digits
    for _ in range(20):
        code = "".join(secrets.choice(alphabet) for _ in range(length))
        if not user_model.objects.filter(referral_code=code).exists():
            return code
    raise RuntimeError("Could not generate a unique referral code.")


class CustomSocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Populates custom FindMe.Room user fields on Google signup while keeping
    the referral program (5 invites = 20% discount) working end-to-end.
    """

    def _extract_full_name(self, sociallogin, data=None):
        extra = sociallogin.account.extra_data or {}
        data = data or {}

        name = (extra.get("name") or data.get("name") or "").strip()
        if not name:
            first = (extra.get("given_name") or data.get("first_name") or "").strip()
            last = (extra.get("family_name") or data.get("last_name") or "").strip()
            name = f"{first} {last}".strip()

        if not name:
            email = (sociallogin.user.email or extra.get("email") or "").strip()
            if "@" in email:
                name = email.split("@", 1)[0]

        return name

    def _apply_custom_fields(self, request, sociallogin, data=None):
        User = get_user_model()
        user = sociallogin.user

        # 1. Populate full_name from Google profile
        if hasattr(user, "full_name") and not user.full_name:
            user.full_name = self._extract_full_name(sociallogin, data)

        # 2. Default role to 'Guest'
        if hasattr(user, "role") and not user.role:
            user.role = "Guest"

        # 3. Auto-generate unique referral_code if empty
        if hasattr(user, "referral_code") and not user.referral_code:
            user.referral_code = _generate_unique_referral_code(User)

        # 4. Link referred_by if ref_code exists in session
        if request is not None and hasattr(user, "referred_by") and not user.referred_by_id:
            raw_ref = request.session.get("ref_code")
            if isinstance(raw_ref, str) and raw_ref.strip():
                inviter = User.objects.filter(
                    referral_code__iexact=raw_ref.strip()
                ).first()
                if inviter and inviter.pk != user.pk:
                    user.referred_by = inviter
                request.session.pop("ref_code", None)

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        self._apply_custom_fields(request, sociallogin, data)
        return user

    def save_user(self, request, sociallogin, form=None):
        # Populate before super().save_user() so all fields exist on initial INSERT
        self._apply_custom_fields(request, sociallogin)
        return super().save_user(request, sociallogin, form=form)