web: gunicorn config.wsgi --bind 0.0.0.0:$PORT --access-logfile -
postdeploy: python manage.py migrate --noinput
