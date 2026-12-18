# Future Connect - server API for the Flutter app

Server code of the employee HR app, inside the Frappe app `future`:

- `future/mobile/api/v1/` - ported hr_api endpoints (attendance, leave, expenses, approvals, payslips ...).
- `future/mobile/connect/` - Future Connect additions (home, calendar, social wall, policies, community, more, approval chain).

Every endpoint is a whitelisted method: `GET|POST /api/method/<dotted.path>` (also `/api/v2/method/<dotted.path>`).
GET parameters go in the query string, POST parameters in a form or JSON body. Responses are wrapped by Frappe
as `{"message": <value>}` unless noted. All paths below start with `future.mobile.`.

## 1. Sign-in

1. `GET api.v1.public.site_info` (guest) -> `company, logo_url, accent_light, accent_dark, hr_api_version, min_app_version, oauth_client_id, social_logins[], time_zone`.
   `POST api.v1.public.account_exists` (guest, `login`) tells the app whether to continue with this server.
2. Password sign-in: `POST api.v1.auth.login` (guest, `usr`, `pwd`) answers like Frappe's token endpoint, without the `message` wrapper:
   `{access_token, refresh_token, expires_in (3600), token_type: "Bearer", scope}`. Send `Authorization: Bearer <access_token>` afterwards.
   Refusals: `{error, error_description}` with 401 `invalid_grant` (bad credentials or locked), 403 `access_denied` (2FA, expired password, IP or hour policy), 417 `MobileSignInNotConfigured`, 429 rate limit.
3. Social sign-in (OAuth authorization code with PKCE): `POST api.v1.public.social_login_url` (`provider`, `redirect_to` = the site's authorize URL for the client) returns the provider URL; open it in the system browser.
   - OAuth Client: app name **Future Connect** (created by `after_migrate`), `client_id` comes from `site_info.oauth_client_id`, scope `all`.
   - Redirect URI: `in.edfuture.hr://oauth`. Send `code_challenge` (S256) and `state` to `/api/method/frappe.integrations.oauth2.authorize`, then exchange the code at `/api/method/frappe.integrations.oauth2.get_token` with `code_verifier`.
   - Refresh: `get_token` with `grant_type=refresh_token`. Revoke on sign-out: `/api/method/frappe.integrations.oauth2.revoke_token`. A refresh revokes the previous token pair.
4. After sign-in call `connect.home.bootstrap` (Home) and `api.v1.bootstrap.get` (profile, approvals counts, push info).

### Adding a redirect URI (HR)

Desk -> OAuth Client -> **Future Connect** -> "Redirect URIs" (one per line). Keep `in.edfuture.hr://oauth`; add another scheme only for a test build.
"Skip Authorization" is switched on automatically while the site has an enabled Social Login Key.

## 2. Errors

- v1 (`/api/method`): HTTP status plus `{"exc_type": "<ExceptionName>", "exception": "...", "_server_messages": "<JSON string list of {message, ...}>"}`. Show the text of `_server_messages` to the user. Typical: `ValidationError` 417, `PermissionError` 403, `DoesNotExistError` 404, `PoliciesPending` 403.
- v2 (`/api/v2/method`): `{"errors": [{"type": "<ExceptionName>", "message": "...", "exception": "..."}]}`; read `errors[0].type`.
- **PoliciesPending** (403): mandatory HR policies are unacknowledged. Every `future.mobile.*` call except `api.v1.auth.*`, `api.v1.profile.*`, `api.v1.public.*`, `api.v1.push.*` and `connect.policies.*` is refused until the employee acknowledges them. On this error (v1 `exc_type`, v2 `errors[0].type`) open the policy screen: `connect.policies.pending`, then `acknowledge` each.
- A login with no employee linked gets 403 `PermissionError` "No employee linked to your login." from every `connect.*` endpoint.

## 3. Endpoints by screen

`(GET)` or `(POST)` after the path; parameters in brackets are optional.

### Home

| Path | Params | Response |
| --- | --- | --- |
| `connect.home.bootstrap` (GET) | - | `employee, today_punch {in, out, hours, status}, balances {CL, SL, EL, COFF}, comp_off_expiry (date or null), regularisations_left, slider[], celebrations_counts {birthdays, anniversaries, new_joiners}, updates_preview[], unread_notifications, approvals_pending, pending_policies[]` |
| `api.v1.bootstrap.get` (GET) | - | `user, employee, is_approver, approvals_count, approvals_counts {kind: n}, approvals_total, unread_notifications, settings {allow_checkin, geolocation}, push {available, site, user}` |

### Attendance and check-in

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.checkin.status` (GET) | - | next action, last log, geofence |
| `api.v1.checkin.create` (POST) | `log_type` (IN/OUT), [`latitude, longitude, accuracy, is_mocked`] | the recorded log |
| `api.v1.checkin.list` (GET) | [`date`] | logs of the day, oldest first |
| `connect.calendar.month` (GET) | [`month` YYYY-MM] | `{month, days: [{date, code, half_code, pending}], summary {present, absent, leave, od, lop, week_off, holiday}}`. Codes: PR present, AB absent, H holiday, WO week off, OD on duty, RG regularised, CL/SL/EL/DOT/COFF leave types, LOP leave without pay, LV any other leave, null before joining/after relieving |
| `api.v1.attendance.calendar` (GET) | [`month`] | older calendar (status per day), kept for released builds |
| `api.v1.attendance.request_create` (POST) | `from_date, to_date, reason` (Work From Home / On Duty), [`explanation, half_day, half_day_date, include_holidays`] | `{name, status, ...}` |
| `api.v1.shift.request_options` (GET) | - | `{shift_types[{name,start,end}], approver, current_shift}` |
| `api.v1.shift.request_create` (POST) | `shift_type, from_date`, [`to_date`] | the new Shift Request |

### Leave

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.leave.balances` (GET) | - | `[{leave_type, balance, ...}]` |
| `api.v1.leave.types` (GET) | - | leave types the employee may apply for |
| `api.v1.leave.holidays` (GET) | [`upcoming_only`=1] | `[{date, description}]` |
| `api.v1.leave.preview` (GET) | `leave_type, from_date, to_date`, [`half_day, half_day_date`] | `{days, balance, balance_after, approver, parts?}` |
| `api.v1.leave.apply` (POST) | `leave_type, from_date, to_date`, [`half_day, half_day_date, reason`] | `{name, status, total_leave_days, names[], split}` |
| `api.v1.leave.withdraw` (POST) | `name` | `{name, status}` |
| `connect.leave.types` (GET) | - | `[{leave_type, role, hint, balance}]`: the `api.v1.leave.types` rows (same order) with the policy role (`CL`, `SL`, `EL`, `DOT`, `COFF` or null, from the `*_leave_type` settings), a hint from the Leave Type's Future Leave Rules (`"3–7 days"`, `"at least 3 days"`, `"up to 10 days at a time"`, `"up to 2 days a month"`, comma-joined), or, for a type without those rules, from the settings (`"1 per month"`, `"Valid 60 days"`; else null) and the balance (null for types without one) |
| `connect.compoff.request` (POST) | `work_date`, [`reason, half_day`=0] | `{name, status}`. Creates a Compensatory Leave Request for the caller (comp-off leave type); HRMS's holiday and attendance checks come back as a `ValidationError`; the approval chain routes it |
| `connect.compoff.requests` (GET) | - | the caller's comp-off credit requests, newest first: `[{name, work_date, reason, status: Pending/Approved/Rejected/Cancelled, creation}]` |

**Split leave.** A request that crosses a month boundary is split into one Leave Application per month so each is checked against its own allocation. `preview` then adds `parts: [{from_date, to_date, days, balance}]` (the top-level `balance` and `balance_after` are the first part's). `apply` returns the first part's `name, status, total_leave_days` plus `names` (all application names, in date order) and `split: true`. Either every part is created or none. A request inside one month returns `names: [name]`, `split: false`.

Leave rules enforced on the server (Future Connect Settings): Casual and Sick limited per month, Privilege (EL) between `el_min_days` and `el_max_days` days, Dot Leave per month and gender, Compensatory Off valid for `comp_off_valid_days`. A refused rule is a `ValidationError` with the sentence to show.

### Requests (my requests, withdraw)

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.requests.mine` (GET) | [`kind`=leave, `status`, `start`, `page_length`] | `[{name, kind, title, from_date, to_date, days, status, posting_date}]` |
| `api.v1.requests.get` (GET) | `kind, name` | detail, timeline, `withdraw_removes` |
| `api.v1.requests.withdraw` (POST) | `kind, name` | `{name, status, removed}` |

`kind` is one of `leave, attendance, shift, expense, advance` (see `kinds/`).

### Expenses and advances

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.expense.options` (GET) | - | `{currency, precision, types[], approver, limits, unavailable}` |
| `api.v1.expense.create` (POST multipart) | `items` (JSON `[{expense_type, expense_date, amount, description}]`), [`remark, request_id`], file parts named `receipts` | `{name, status, receipts, duplicate}` |
| `api.v1.expense.receipt` (GET) | `name, file` | the receipt file |
| `api.v1.advance.balance` (GET) | - | outstanding advances `{currency, precision, total, totals[], ...}` |
| `api.v1.advance.create` (POST) | `purpose, amount` (string, "50.000"), [`request_id`] | `{name, status, duplicate}` |

### Approvals (managers, HR admins, team leads)

The approval chain is HR Admin (level 1) -> Team Lead (level 2) -> Reporting Manager (level 3). The app uses the same endpoints at every level.

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.approvals.counts` (GET) | - | `{kind: n}` |
| `api.v1.approvals.queue` (GET) | [`kind`=leave] | requests waiting for the user |
| `api.v1.approvals.get` (GET) | `kind, name` | detail, context, actions, `decidable_in_app` |
| `api.v1.approvals.act` (POST) | `kind, name, decision` (approve/reject), [`reason` (required to reject), `expected_modified`] | `{name, status, docstatus}`; with an active Workflow `decision` is the workflow action name |

### Payslips

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.payslip.list` (GET) | [`year`] | `{year, years[], slips[]}` |
| `api.v1.payslip.get` (GET) | `name` | header, totals, earnings, deductions |
| `api.v1.payslip.pdf` (GET) | `name` | `application/pdf` |

Payslips are only ever served to the employee they belong to; a custodian or approver sees nothing.

### Profile documents

| Path | Params | Response |
| --- | --- | --- |
| `connect.profile.documents` (GET) | - | `[{name, file_name, file_type, file_size, creation}]`: Files on the caller's own Employee record with **Show in app** ticked, newest first |
| `connect.profile.document` (GET) | `file` (File name) | the file as a download; `PermissionError` unless it is on the caller's own Employee and ticked **Show in app** (same error as for another employee's file) |

### Social wall (community)

| Path | Params | Response |
| --- | --- | --- |
| `connect.social.feed` (GET) | [`start`=0, `page_length`=20 (max 50), `kind`=all] | `kind`: `all`, `events`, `birthday`, `anniversary`. `all` and `events` also include your own Pending posts (`status` "Pending", `mine` true; nobody else's). Posts: `{name, kind: "post", post_type, status, employee, employee_name, designation, employee_image, content, image_url, like_count, comment_count, liked, mine, creation}`; birthday/anniversary entries carry the celebration fields with `kind` |
| `connect.social.slider` (GET) | - | newest 10 approved posts (same shape) |
| `connect.social.create` (POST multipart) | `content` (max 2000 chars), [`request_id`] (32 hex chars, one per form session), optional file part `image` | the new post, `status` Pending when moderation is on; with a known `request_id` the existing post and `duplicate: true` (nothing is created) |
| `connect.social.image` (GET) | `post` | the post's picture (approved posts; a Pending one only to its author and HR); use the post's `image_url` |
| `connect.social.like` (POST) | `post` | `{liked, like_count}` (toggles) |
| `connect.social.comments` (GET) | `post` | `[{name, user, user_name, comment, creation, mine}]` |
| `connect.social.comment` (POST) | `post, comment` (max 1000) | the comment |
| `connect.social.delete_comment` (POST) | `name` | `{comment_count}` (own comment, or HR) |
| `connect.social.report` (POST) | `post, reason` | `{reported: true}` |
| `connect.community.celebrations` (GET) | [`date`] | `{birthdays[], anniversaries[], new_joiners[], upcoming_birthdays[]}`; entries `{employee, employee_name, designation, department, image, ...}`; `image` is site-relative (`/files/...`, or the `connect.community.photo` path for a private photo) |
| `connect.community.wish` (POST) | `employee`, [`message`] | sends an in-app wish and push; one per colleague per day |
| `connect.community.photo` (GET) | `employee` | a private employee photo, served with the user's login |
| `connect.community.updates` (GET) | [`start, page_length, update_type`] | institution updates `[{name, title, update_type, cover_image, body, video_url, published_on}]`; `cover_image` is a site-relative path (`/files/...`) the app resolves against its own base URL |

**Photo upload (multipart).** `connect.social.create` is a `multipart/form-data` POST: text field `content` and one file part named **`image`** (not a form field with base64; that is refused with "Send the picture as a multipart file part named image."). Only JPEG and PNG, recognised by content, up to `post_image_max_mb` (default 5) MB; the server re-encodes the image (EXIF removed). `post_image_hint` in the settings is the size the app should suggest (default "1200 x 675 px (16:9)"). A refused image creates no post.

### Policies

| Path | Params | Response |
| --- | --- | --- |
| `connect.policies.list` (GET) | - | `[{name, title, category, summary, file_url, version, mandatory, acknowledged}]` |
| `connect.policies.pending` (GET) | - | names of unacknowledged mandatory policies |
| `connect.policies.acknowledge` (POST) | `policy`, [`app_version`] | `{pending: n}`; acknowledging twice is harmless |

### More (help, links, courses)

`connect.more.info` (GET) -> `{social_links {instagram, facebook, linkedin, youtube, website}, help {hr, it, support_email, hod, reporting_manager}, courses[{name, title, program, description, fees, brochure, video_url}]}`. Contacts are `{name, phone, email}` or null. A brochure in a private file is returned as null. `brochure` stays an absolute URL because it opens in an external browser.

### Notifications and push

| Path | Params | Response |
| --- | --- | --- |
| `api.v1.notifications.list` (GET) | [`start, page_length`] | `{items[{name, event, kind, doc, title, body, read, created}], unread, has_more}` |
| `api.v1.notifications.read` (POST) | `name` | `{name, read}` |
| `api.v1.notifications.read_all` (POST) | - | `{unread: 0}` |
| `api.v1.push.register` (POST) | `device_id, platform, token`, [`app_version`] | `{registered}` |
| `api.v1.push.unregister` (POST) | `device_id` | `{unregistered}` |
| `api.v1.profile.set_language` (POST) | `lang` | - |

## 4. Future Connect Settings (HR: Desk -> Future Connect Settings)

| Field | Default | Meaning |
| --- | --- | --- |
| `cl_leave_type`, `sl_leave_type`, `el_leave_type`, `dot_leave_type`, `comp_off_leave_type` | Casual Leave, Sick Leave, Privilege Leave, Dot Leave, Compensatory Off | Which Leave Types play which role |
| `cl_days_per_month`, `sl_days_per_month` | 1, 1 | Monthly allotment of Casual and Sick leave |
| `el_min_days`, `el_max_days` | 3, 7 | Shortest and longest Privilege Leave request |
| `dot_max_per_month`, `dot_allowed_gender` | 1, Female | Dot Leave limit and who may take it |
| `regularisation_max_per_month` | 5 | Attendance regularisations per month (On Duty and rejected requests do not count) |
| `joiner_cutoff_day` | 15 | Joiners after this day of the month get no CL/SL that month (0 = always allocate) |
| `comp_off_valid_days` | 60 | Days a compensatory allocation stays valid |
| `policy_gate` | on | Turns the PoliciesPending gate on or off |
| `post_moderation` | on | New posts wait for HR approval |
| `post_image_hint`, `post_image_max_mb` | 1200 x 675 px (16:9), 5 | Photo guidance and size limit |
| `instagram_url`, `facebook_url`, `linkedin_url`, `youtube_url`, `website_url` | empty | Links on the More screen |
| `hr_contact_*`, `it_contact_*` (name, phone, email), `support_email` | empty | Help contacts |

## 5. Handover notes

- **Employee documents.** Me > Documents shows only files on the Employee record with **Show in app** ticked (File form). New attachments are hidden by default.
- **Public uploads.** Institution Update cover images and Connect Course brochures are served by plain URL, so the files must be public (File "Is Private" off). A private cover or brochure is returned as `null`, not as a broken link. Upload them as public files in Desk.
- **Changing approvers.** When HR changes an employee's HR Admin or Team Lead and saves the Employee, that employee's open chain requests follow the new approver automatically. A request is never sent back to an earlier level. An HR Manager can approve or reject on behalf of the current level with the form buttons. The approver field on a chain request cannot be edited by hand.
- **Desk entries follow the same rules.** The leave rules (Privilege Leave 3-7 days, DOT Leave gender, monthly cap and adjacency) also apply to leave entered in Desk.
- **Mid-month joiners.** Employees who join after the New Joiner Cutoff Day (default 15; `joiner_cutoff_day`, 0 = always allocate) get no Casual/Sick Leave for their joining month; they are allocated from the next month.
- **On Duty.** Attendance Requests with reason On Duty (and rejected ones) do not count toward the monthly regularisation limit.
- **Lowering a limit.** Lowering a limit in Future Connect Settings can stop an older open request from being approved at the next level.
- **When the chain is active.** The three-level chain applies only to employees who have **Employee HR Admin** (`custom_hr_admin`) or **Team Lead** (`custom_team_lead`) set. Without either, the single-approver routing (leave approver / expense approver / shift approver) runs as before.
- **Employee needs a user.** Every `connect.*` endpoint needs the login to be linked to an Employee (`user_id`).
- **Social posts.** HR Managers are notified of pending posts and reports; approve them in Desk (Social Post).

## 6. Live deploy runbook

1. Run `bench migrate`.
2. Check that the Leave Type names in Future Connect Settings match the site.
3. Run `bench --site <site> execute future.mobile.connect.allocations.allocate_month` once for the current month. It is idempotent, so it is safe to re-run. The mid-month joiner rule is the `joiner_cutoff_day` setting (default 15); check it first.
4. Fill in the Settings contacts and links.
5. Leave Employee HR Admin / Team Lead empty until the approver data arrives; until then the existing single-approver routing runs.
6. Publish HR Policies only once the app handles PoliciesPending.
