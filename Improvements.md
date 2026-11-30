## Gayn Kator — Additional UI/UX & Role Logic Improvements

### 1. Banner & Media Updates

* **Banner Background & Overlay:** Add a background image to the banner section layered with a transparent blur overlay effect.
* **Banner Typography:** Style the banner title using a professional handwritten-style font.
* **Nut Hallow Banner:** Embed the previously created animation video into the Nut Hallow banner section.

---

### 2. Layout & Alignment Fixes

* **Footer Spacing:** Fix the left-and-right horizontal spacing and alignment issues in the footer.

---

### 3. Access Control & Permissions

* **Public Note Previews:** Ensure note preview images are always visible on the home page even when a user is not logged in, while keeping the full note details restricted to authenticated users only.
* **Campus Manage Role Logic:**
* Separate the **Teacher** role from general **Members** on the Campus Manage page (a teacher should be listed/treated strictly as a teacher, not a regular member).
* Prevent teachers from assigning themselves the **CR (Class Representative)** role or suspending their own accounts.

## Gayn Kator — Deployment & Environment Configuration

### 4. Fresh Database Migration (Clean Start, No Fake Data)

* **Wipe Old Migration Files:** Delete all migration files inside each app's `migrations/` folder **except** `__init__.py` (be careful not to touch virtual environment directories).
* **Reset Database & Migration History:** Drop/recreate the database (or truncate tables and clear `django_migrations`) so no old migration records or seed/fake data remain.
* **Generate & Apply Clean Migrations:** Run `python manage.py makemigrations` followed by `python manage.py migrate` to build a clean initial schema from your current models with zero dummy/fake records.
* **Create Real Admin Account:** Run `python manage.py createsuperuser` to set up your actual administrative login.
