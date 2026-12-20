# Training dashboard

A personal dashboard for Garmin data. GitHub syncs it about once an hour and hosts it for free, so
no computer has to be on. Nothing personal in this project is readable without the password.

## How it works

1. `.github/workflows/sync.yml` runs `cloud.py run` every hour, or when you press Refresh.
2. It decrypts the stored data, pulls what is new from Garmin (read-only), builds the page and
   sends any alerts.
3. It encrypts the page and the data, publishes the page with GitHub Pages and saves the data on
   the `data` branch.
4. The phone downloads the encrypted page and unlocks it with the password, on the phone.

## Put it on an iPhone (iOS 16.4 or later)

1. Open the page address in Safari.
2. Tap **Share**, then **Add to Home Screen**, then **Add**.
3. Open **Training** from the Home Screen and type the password. The phone remembers it.
4. Tap the bell, then **Turn on alerts here**, then **Allow**. This takes a minute or two.
5. Tap **Send a test**.

On Android: open the address in Chrome, then the menu, then **Install app**.

## Alerts

Change them with the bell button.

| Alert | When |
|---|---|
| New activity | after the sync that finds it |
| Low recovery | once a day, when at least 2 warning signs show up |
| Weekly summary | Sunday from 09:00, about the week that just ended |
| Sync failing | after 3 failed syncs in a row, once per outage |

Warning signs: HRV not balanced, sleep score below 60, under 6 hours of sleep, resting HR 5 or more
above the 30-day average, Body Battery peak below 50. Nothing is sent between 22:00 and 07:00.

## Security

- The page and the data are encrypted with AES-256-GCM. The key comes from the password
  (PBKDF2, 600,000 rounds). Anyone can download the encrypted files, so the password must stay
  long and random.
- The Garmin key, the password and the refresh token are GitHub Actions secrets.
- The refresh token may only start runs in this one project. It is stored inside the encrypted page.
- Run logs are public, so they only say whether a sync worked.
- Alerts are encrypted for the phone. Apple or Google just passes them on.
- `.gitignore` blocks every file that is not listed in it.
- Lost phone: change the password (below) and delete the refresh token on GitHub.

## Maintenance

- **Refresh stopped working:** the refresh token expired. Make a new one and run
  `gh secret set REFRESH_TOKEN`.
- **Garmin key changed:** run `gh secret set GARMIN_PERSONAL_API_KEY`.
- **New password:** the stored data has to be encrypted again with it. Change `DASH_PASSWORD` in
  `.env.local`, run `python cloud.py seed`, push `state.enc` to the `data` branch, then update the secret.

## On a computer

`python serve.py` shows the same dashboard at http://localhost:8765 from local data.
`python test_app.py` and `python test_cloud.py` run the checks.
Needs Python 3.12 and `python -m pip install -r requirements.txt`.
