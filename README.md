# FindMe.Room

Student hostel and property booking web application built with Django 6.1, PostgreSQL (Supabase), Bootstrap 5, and ReportLab for Bahria University ICT Lab Project #19.

## Live Deployment

* Live URL: https://find-com.vercel.app/
* Repository: https://github.com/HaiderSalmanJaved/find.com

## Local Setup

1. Clone the repository: git clone https://github.com/HaiderSalmanJaved/find.com.git
2. Create and activate virtual environment: python -m venv venv && venv\Scripts\activate
3. Install dependencies: pip install -r requirements.txt
4. Configure .env (never commit .env), then run: python manage.py migrate && python manage.py createsuperuser && python manage.py runserver

## Test Credentials

* Admin: created via createsuperuser or set Admin role in /admin/
* Owner: register via /signup/ with Owner role or set in /admin/
* Guest: register via /signup/ with Guest role or set in /admin/
