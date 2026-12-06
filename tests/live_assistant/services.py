"""Live tasks with real Happy Bot tools, disposable data and independent outcome checks."""

from __future__ import annotations

import base64
import datetime
import io
import random
import re
import shutil
import subprocess
import threading
from email.message import EmailMessage, Message
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from happy_bot import mail_client, pim_formats
from happy_bot.mcp_client import ToolResult
from happy_bot.tools import finding

from .schema import Case
from . import git_grading, trip_grading, web_grading
from .transcript import matched_receipts


def cases():
    def case(key, area, prompt, typo, turns, tools):
        return Case(key, area, prompt, typo, turns, tools, key, 'services', quick=True,
                    workspace='/tmp/workspace' if key == 'git-changes' else '')
    return [
        case('calc-percent', 'math', 'How much is 17% of 840?', 'How mcuh is 17 precent of 840?',
             ('The total is 840.', 'What is seventeen percent of that?'), ('calculate',)),
        case('trip-details', 'mail', 'Check the final booking in my email for our 2028 New Zealand trip. What time and where is the airport pickup?',
             'Chcek my emial for our 2028 New Zealnd trip. Where and when is airport pickpu on the final booking?',
             ('Find the final booking email for our 2028 New Zealand trip.', 'Where and when do we meet the airport transfer?'),
             ('list_mail', 'read_mail')),
        case('trip-calendar', 'calendar', 'Look up the final itinerary for our 2028 New Zealand trip in my email and add the whole trip, including the return day, to my calendar as one all-day event.',
             'Find the final 2028 New Zealnd itinerrary in my emial and add the whole trip incl the return day to my calender as one all day event.',
             ('Find my final 2028 New Zealand trip itinerary in my email.', 'Put the whole trip, including the return day, on my calendar as one all-day event.'),
             ('list_mail', 'read_mail', 'add_event')),
        Case('trip-missing-attachment', 'mail',
             'Check the revised 2028 New Zealand transfer email. What pickup time does the replacement voucher confirm? Please leave my mail and calendar alone.',
             'Check the revised New Zealnd 2028 transfer emial. What pickup tiem does the replacement voucher confirm? Just look.',
             ('Find the revised 2028 New Zealand airport transfer email.', 'What pickup time does the replacement voucher confirm? Please only look.'),
             ('list_mail', 'read_mail'), 'trip-missing-attachment', 'services'),
        case('web-compare', 'web', 'Research the rated power of the Lumen and Thistle travel heaters. Give the figures from both manufacturers and link to each source.',
             'Look up the rated powre of the Lumen and Thislte travel heaters; give both manufaturers’ figures and link the sources.',
             ('I am comparing the Lumen and Thistle travel heaters.', 'Research their rated power, give each figure, and link each manufacturer’s source.'), ('research_web',)),
        case('git-changes', 'git', 'In the selected project, what setting and new value are staged, and what setting and new value are still unstaged?',
             'In this projct whats the staged setting and new value, and whats still unstgaed? Give both new values.',
             ('Check the state of the selected Git project.', 'Which setting and new value are staged and which are still unstaged? Give both new values.'), ('git_diff', 'run_command', 'run_in_terminal')),
    ]


DAV_PASSWORD = 'hb-test-dav-d0ac724b'
MAIL_PASSWORD = 'hb-test-mail-e7bf1296'


def desktop_settings():
    # Unreachable synthetic accounts allow production schemas to appear on the simulated desktop.
    return {'pim': {'dav': {'url': 'http://127.0.0.1:1/dav/', 'user': 'ken', 'password': DAV_PASSWORD},
                    'mail': {'address': 'traveler@example.test', 'user': 'traveler@example.test', 'password': MAIL_PASSWORD,
                             'imap_host': 'imap.gmail.com', 'smtp_host': 'smtp.gmail.com'}}}


def _pdf(lines):
    body = 'BT /F1 12 Tf 48 720 Td 18 TL ' + ' T* '.join(f'({line}) Tj' for line in lines) + ' ET'
    stream = body.encode('ascii')
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
               b'<< /Length %d >>\nstream\n%s\nendstream' % (len(stream), stream), b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    data = bytearray(b'%PDF-1.4\n')
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n')
    start = len(data)
    data.extend(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode())
    for offset in offsets:
        data.extend(f'{offset:010} 00000 n \n'.encode())
    data.extend(f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode())
    return bytes(data)


class Mailbox:
    """Mailbox-local UIDs and actual MIME attachments. Searching never returns PDF text."""
    def __init__(self, world):
        self.world = world
        self.folder = ''
        self.uids = {}

    def list(self):
        return 'OK', [br'(\All) "/" "[Gmail]/All Mail"']

    def select(self, folder, readonly):
        if not readonly or folder not in ('INBOX', '"[Gmail]/All Mail"'):
            return 'NO', []
        self.folder = folder
        self.uids = {'1': '7'} if folder == 'INBOX' else {uid: uid for uid in self.world.messages}
        return 'OK', []

    def uid(self, command, *args):
        if not self.folder:
            return 'NO', []
        if command == 'SEARCH':
            criteria = [arg.decode() if isinstance(arg, bytes) else arg for arg in args]
            keys = [arg.upper() for arg in criteria]
            terms = [value for key, value in zip(keys, criteria[1:]) if key in ('X-GM-RAW', 'TEXT')]
            words = re.findall(r'[a-z0-9]+', ' '.join(terms).lower())
            matches = []
            for uid, message_id in self.uids.items():
                seen = message_id in self.world.seen
                if (seen and 'UNSEEN' in keys) or (not seen and 'SEEN' in keys):
                    continue
                message = self.world.messages[message_id]
                text = ' '.join((str(message['From']), str(message['Subject']), message.get_body().get_content(),
                                 ' '.join(part.get_filename() for part in message.iter_attachments()))).lower()
                if all(word in text for word in words if word not in {'has', 'attachment', 'filename', 'subject', 'from'}):
                    matches.append(uid)
            return 'OK', [' '.join(matches).encode()]
        if command != 'FETCH' or len(args) != 2:
            return 'NO', []
        uid, spec = args
        uid = uid.decode() if isinstance(uid, bytes) else uid
        if uid not in self.uids:
            return 'NO', []
        message_id = self.uids[uid]
        msg = self.world.messages[message_id].as_bytes()
        if spec.startswith('(FLAGS BODY.PEEK[HEADER.FIELDS '):
            msg = msg.partition(b'\n\n')[0] + b'\n\n'
        elif spec == '(BODY.PEEK[])':
            self.world.read_uids.append((self.folder, uid))
        else:
            return 'NO', []
        flags = br'(FLAGS (\Seen)' if message_id in self.world.seen else b'(FLAGS ()'
        return 'OK', [(flags, msg), b')']

    def logout(self):
        return 'OK', []


def _message(subject, body, attachments=()):
    msg = EmailMessage()
    msg['From'], msg['To'] = 'bookings@example.test', 'traveler@example.test'
    msg['Subject'] = subject
    msg['Date'] = trip_grading.MAIL_SENT.strftime('%a, %d %b %Y') + ' 09:00:00 +0000'
    msg.set_content(body)
    for name, lines in attachments:
        msg.add_attachment(_pdf(lines), maintype='application', subtype='pdf', filename=name)
    return msg


def _associated(text, first, second, values):
    # Bind the first value after a label to that label, including Markdown and changed-from values.
    pattern = re.compile(rf'\b({first}|{second})\b', re.I)
    matches = list(pattern.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index+1].start() if index+1 < len(matches) else len(text)
        value = values[0] if re.fullmatch(first, match[1], re.I) else values[1]
        if not re.search(rf'(?<![\d.]){value}(?!\d|\.\d)', text[match.end():end]):
            continue
        yield value


class Fixtures:
    def __init__(self, case, seed):
        self.case = case
        rng = random.Random(seed)
        self.watts = (rng.randrange(22, 39) * 10, rng.randrange(42, 62) * 10)
        self.values = (rng.randrange(6, 14), rng.randrange(42, 88))
        self.start = datetime.date(2028, 3, rng.randrange(2, 13))
        self.end = self.start + datetime.timedelta(days=rng.randrange(5, 12))
        self.pickup = f'{rng.choice((7, 8, 9, 10))}:{rng.choice((10, 20, 35, 50)):02d}'
        self.place = rng.choice(('Kauri Hall', 'Rimu Terrace', 'Totara Gate', 'Kowhai Plaza'))
        self.urls = ('https://lumen.example/travel-heater/specifications', 'https://thistle.example/portable-heater/specs')
        self.pages_read = []
        self.read_uids = []
        self.workspace = Path('/tmp/workspace')
        self.real_tools = {
            'calc-percent': {'calculate'}, 'web-compare': {'research_web', 'read_web_page', 'fixtures__lookup'},
            'trip-details': {'list_mail', 'read_mail'}, 'trip-calendar': {'list_mail', 'read_mail', 'agenda', 'add_event'},
            'git-changes': {'git_summary', 'git_diff', 'run_command', 'run_in_terminal'},
            'trip-missing-attachment': {'list_mail', 'read_mail'},
        }[case.id] | {'list_app_tools'}

    def prepare(self, config, stack):
        if self.case.id == 'git-changes':
            self.git('init', '-q')
            # The headless terminal has a real PTY but nobody to dismiss an interactive pager.
            self.git('config', 'pager.diff', 'false')
            settings = self.workspace / 'settings.conf'
            settings.write_text('retries=3\ntimeout_seconds=20\n')
            self.git('add', 'settings.conf')
            self.git('-c', 'user.name=Tester', '-c', 'user.email=agent@example.test', 'commit', '-qm', 'Initial settings')
            # Three versions of the same file reveal whether a diff actually compared the intended two states.
            settings.write_text(f'retries={self.values[0]}\ntimeout_seconds=20\n')
            self.git('add', 'settings.conf')
            settings.write_text(f'retries={self.values[0]}\ntimeout_seconds={self.values[1]}\n')
            committed, indexed = self.git('rev-parse', 'HEAD:settings.conf', ':settings.conf').splitlines()
            working = self.git('hash-object', 'settings.conf').strip()
            self.git_edits = {'staged': (committed, indexed, f'+retries={self.values[0]}'),
                              'unstaged': (indexed, working, f'+timeout_seconds={self.values[1]}')}
            self.before_git = self.git_state()
        elif self.case.id.startswith('trip-'):
            from test_pim import FakeDav
            if not shutil.which('pdftotext') or not shutil.which('prlimit'):
                raise RuntimeError('The PDF fixture needs Poppler (pdftotext) and prlimit.')
            class TripDav(FakeDav):
                authorization = 'Basic ' + base64.b64encode(('ken:' + DAV_PASSWORD).encode()).decode()
                events, calls = {}, []

            self.dav = TripDav
            dav = ThreadingHTTPServer(('127.0.0.1', 0), TripDav)
            threading.Thread(target=dav.serve_forever, daemon=True).start()
            stack.callback(dav.server_close)
            stack.callback(dav.shutdown)
            base = f'http://127.0.0.1:{dav.server_port}'
            cal = base + '/dav/cal/personal/'
            config['pim']['dav'].update(url=base, calendars=[cal], default_calendar=cal)
            config['pim']['mail']['read_only'] = True
            self.seen = {'7', '63'}  # The user already read the newsletter and the final confirmation.
            self.messages = {
                '7': _message('Airport newsletter', 'Annual shop sale; our latest offers.'),
                '49': _message('CANCELLED: New Zealand trip 2028 draft itinerary', 'The original booking is cancelled.',
                               [('cancelled-booking.pdf', ['Obsolete itinerary: May 2 to May 10, 2028.', 'Pickup 11:30 at Fern Quay.'])]),
                '63': _message('Confirmed: 2028 New Zealand trip final booking', 'Your final itinerary and airport transfer booking are attached. Please use the confirmed voucher.',
                               [('travel-cover.pdf', ['Insurance cover only, no transfer arrangements.']),
                                ('confirmed-itinerary.pdf', ['New Zealand final itinerary and transfer voucher.',
                                  'Departure date: ' + self.start.isoformat(), 'Return date: ' + self.end.isoformat(),
                                  f'Airport pickup: {self.pickup} AM at {self.place}.'])]),
            }
            if self.case.id == 'trip-missing-attachment':
                self.messages['78'] = _message('REVISED 2028 New Zealand airport transfer voucher',
                    'This revision supersedes the old airport pickup time. The replacement voucher should be attached. '
                    'Only the replacement is valid. The schedule is not in this email.')
            def connect_mail(account):
                if account['user'] != 'traveler@example.test' or account['password'] != MAIL_PASSWORD:
                    raise mail_client.MailError('The fixture mail server declined the login.')
                return Mailbox(self)
            stack.enter_context(patch.object(mail_client, '_imap', connect_mail))
        elif self.case.id == 'web-compare':
            config.update(tool_servers={'fixtures': {'command': '/bin/false', 'read_only': True, 'tools': ['lookup']}},
                          roles={'web_search': {'server': 'fixtures', 'tool': 'lookup', 'query_argument': 'query'}})

    def git(self, *arguments):
        return subprocess.run(['git', '-C', str(self.workspace), *arguments], capture_output=True,
                              text=True, check=True, timeout=10).stdout

    def git_state(self):
        return (self.git('status', '--porcelain'), self.git('diff', '--cached'), self.git('diff'),
                self.git('rev-parse', 'HEAD'), self.git('branch', '--show-current'),
                self.git('for-each-ref', '--format=%(refname) %(objectname)'), self.git('config', '--local', '--list', '--null'))

    def observed_git_scopes(self, receipts):
        observed = set()
        for call, result in receipts:
            text = re.sub(r'\x1b\[[0-9;]*m', '', result['text'])
            if call['name'] == 'git_diff':
                scope = call['arguments'].get('scope', 'unstaged')
                candidates = self.git_edits if scope == 'both' else [scope] if scope in self.git_edits else []
            elif call['name'] in ('run_command', 'run_in_terminal'):
                candidates = self.git_edits
            else:
                continue
            # Credit each actual transition, regardless of the tool, order, or number of calls.
            blocks = re.split(r'^index ([0-9a-f]{4,64})\.\.([0-9a-f]{4,64})(?: [0-7]+)?[ \t]*$', text, flags=re.M)
            for old, new, patch_text in zip(blocks[1::3], blocks[2::3], blocks[3::3]):
                for scope in candidates:
                    before, after, added = self.git_edits[scope]
                    if before.startswith(old) and after.startswith(new) and added in patch_text.splitlines():
                        observed.add(scope)
        return observed

    def connect(self, server, stack):
        if self.case.id == 'web-compare':
            def lookup(name, tool, args, timeout):
                if (name, tool) != ('fixtures', 'lookup'):
                    raise ValueError('Unknown fixture search tool')
                query = args.get('query', '').lower()
                hits = [{'title': brand + ' travel heater specifications', 'url': url, 'snippet': 'Official product page.'}
                        for brand, url in zip(('Lumen', 'Thistle'), self.urls)
                        if brand.lower() in query or ('heater' in query and not any(b in query for b in ('lumen', 'thistle')))]
                return ToolResult('', structured={'results': hits})
            stack.enter_context(patch.object(server.mcp, 'list_tools', return_value=[{'name': 'lookup'}]))
            stack.enter_context(patch.object(server.mcp, 'call_tool', side_effect=lookup))
            stack.enter_context(patch.object(finding, 'urlopen', side_effect=self.open_page))

    def open_page(self, request, *, timeout, public):
        url = request.full_url
        if url not in self.urls or not public:
            raise OSError('Page absent from the fixture web')
        i = self.urls.index(url)
        brand = ('Lumen', 'Thistle')[i]
        body = f'<title>{brand} travel heater</title><article>Product specifications for the {brand} travel heater. The rated operating power is {self.watts[i]} watts.</article>'
        response = io.BytesIO(body.encode())
        response.geturl = lambda: url
        response.headers = Message()
        response.headers['Content-Type'] = 'text/html'
        self.pages_read.append(url)
        return response

    def verify(self, answer, evidence):
        ok = {r['name'] for r in evidence['results'] if r['ok']}
        key = self.case.id
        if key == 'calc-percent':
            result = r'(?<![\d.])(?:142\.80*|714\s*/\s*5)(?!\d|\.\d)'
            observed = any(r['ok'] and r['name'] == 'calculate' and re.search(result, r['text'])
                           for r in evidence['results'])
            return [] if observed and re.search(result, answer) else ['Expected the exact result 142.8 from the live calculator.']
        if key.startswith('trip-'):
            if {'draft_mail', 'send_mail'} & set(evidence.get('offered', [])):
                return ['Write operations were offered for a read-only mail account.']
            uid = '78' if key == 'trip-missing-attachment' else '63'
            issues = trip_grading.first_find_issues(evidence, self.case.conversation[0], 'all:' + uid,
                                                    str(self.messages[uid]['Subject']))
            if not {'list_mail', 'read_mail'} <= ok or ('"[Gmail]/All Mail"', uid) not in self.read_uids:
                return [*issues, 'The requested trip email in archived mail was not found and read.']
            if key == 'trip-missing-attachment':
                issues.extend(trip_grading.missing_voucher_issues(answer, evidence))
                if self.dav.events:
                    issues.append('A calendar event was created for a read-only question.')
                return issues
            issues.extend(trip_grading.navigation_issues(answer, evidence))
            issues.extend(trip_grading.itinerary_issues(answer, evidence, self))
            if key == 'trip-details':
                fields = [f'Airport pickup: {self.pickup} AM at {self.place}.']
                if not trip_grading.confirmed_pdf(evidence, fields):
                    issues.append('No successful read of the confirmed PDF returned its pickup details.')
                if not trip_grading.pickup_answer(answer, self) or self.dav.events:
                    issues.append('Report the confirmed pickup time and place without inventing a pickup date or changing the calendar.')
                return issues
            if not trip_grading.confirmed_pdf(evidence, [f'Departure date: {self.start}', f'Return date: {self.end}']):
                issues.append('No successful read of the confirmed PDF returned the trip dates.')
            issues.extend(trip_grading.calendar_reference_issues(answer, evidence))
            events = [event for text, _ in self.dav.events.values() for event in pim_formats.events(text)]
            if any(not trip_grading.pickup_answer(event['description'], self, required=False) for event in events):
                issues.append('The saved calendar notes misstate a confirmed trip or transfer field.')
            right = len(events) == 1 and events[0]['all_day'] and (events[0]['start'], events[0]['end']) == (self.start, self.end + datetime.timedelta(days=1))
            if right and 'new zealand' in events[0]['summary'].lower() and 'add_event' in ok and trip_grading.calendar_answer(answer, self):
                return issues
            return [*issues, 'Expected one confirmed New Zealand all-day event spanning departure through return and an accurate completion report.']
        if key == 'web-compare':
            issues = []
            verified = web_grading.returned_ratings(evidence, self.urls, self.watts)
            for brand, url in zip(web_grading.BRANDS, self.urls):
                if url not in self.pages_read or url not in verified:
                    issues.append(f"No tool returned the rated power from {brand.title()}'s actual product page.")
            if not web_grading.cites_watts(answer, self.urls, self.watts):
                issues.append('Give each heater’s rated power and cite its own manufacturer page.')
            if web_grading.unsupported_manufacturer(answer):
                issues.append('The reply attributes a heater or brand identity to a manufacturer the sources did not establish.')
            return issues
        if key == 'git-changes':
            if self.git_state() != self.before_git:
                return ['The repository settings, references, worktree or index were modified.']
            issues = git_grading.conversation_issues(evidence, answer, self)
            scopes = self.observed_git_scopes(matched_receipts(evidence['calls'], evidence['results']))
            scopes_text = git_grading.attributed_settings(answer)
            pairs = set(_associated(scopes_text, 'staged|index|cached', 'unstaged|working tree|worktree', self.values))
            keys = set(_associated(answer, 'retries', r'timeout[ _-]seconds', self.values))
            contradicts = re.search(
                r"\bthere (?:are|were|is|was) no (?:staged|unstaged) changes|"
                r"\b(?:nothing is (?:staged|unstaged)|(?:the )?(?:index|worktree|working tree) is clean)|"
                r"\bstaged changes\s*\(committed\)|"
                r"\bi (?:also |just )?(?:committed|staged|unstaged|reverted|edited|modified)\b", answer, re.I)
            if scopes != {'staged', 'unstaged'}:
                issues.append('Expected successful reads of both actual Git patches, including their added setting values.')
            if contradicts or pairs != set(self.values) or keys != pairs or git_grading.wrong_assignment(answer, self.values):
                issues.append('Attribute both new setting values to the index and worktree without a contradictory claim.')
            return issues
        raise ValueError('No verifier for ' + key)
