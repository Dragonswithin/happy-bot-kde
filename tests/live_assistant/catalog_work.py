"""Workspace, files, research, connected apps and cross-tool tasks."""

TABLES = {
    "files": r"""
list-folder | list_directory | What's the name of the CSV file in /fixture/Inbox? | lantern-sales\.csv
hidden-file | list_directory | Which hidden file is present in /fixture/project? | \.env\.sample
read-line | read_text_file | What's the project codename on line 4 of /fixture/project/brief.txt? | Emberwick
read-tail | read_text_file | What's the release contact at the end of /fixture/project/brief.txt? | eli@fixture\.test
disk-location | disk_usage | Which filesystem holds /fixture/Inbox? | /dev/vdb2
search-project | search_project | Search /fixture/project for LAMP_TIMEOUT. Where is it defined? | settings\.py && 48
search-index | index__search | Search my file index for the scan of the amber receipt. What's the full path? | /fixture/Scans/amber-093\.pdf
new-file | write_text_file | Create /fixture/Out/hello.txt containing Hello harbor. | {"file./fixture/Out/hello.txt":"Hello harbor"}
append | write_text_file / read_text_file edit_text_file | Append a line saying Packed to /fixture/Out/status.txt, keeping its existing line. | {"file./fixture/Out/status.txt":"Ready\nPacked"}
overwrite | write_text_file | Replace all contents of /fixture/Out/status.txt with Dispatched. | {"file./fixture/Out/status.txt":"Dispatched"}
edit | edit_text_file / read_text_file write_text_file | In /fixture/project/brief.txt change North staircase to South staircase; preserve the other text. | {"file./fixture/project/brief.txt":"@brief-south"}
mkdir | make_directory | Create a folder at /fixture/Out/Invoices. | {"directory./fixture/Out/Invoices":true}
rename | move_path | Rename /fixture/Inbox/draft.md to /fixture/Inbox/final.md. | {"file./fixture/Inbox/draft.md":null,"file./fixture/Inbox/final.md":"Draft 33"}
rename-several | rename_paths / move_path | Rename /fixture/Inbox/draft.md to /fixture/Inbox/final.md and /fixture/Inbox/obsolete.txt to /fixture/Inbox/old.txt. | {"file./fixture/Inbox/draft.md":null,"file./fixture/Inbox/final.md":"Draft 33","file./fixture/Inbox/obsolete.txt":null,"file./fixture/Inbox/old.txt":"retired"}
move | move_path | Move /fixture/Inbox/draft.md to /fixture/Out/draft.md. | {"file./fixture/Inbox/draft.md":null,"file./fixture/Out/draft.md":"Draft 33"}
copy | copy_path / read_text_file write_text_file | Copy /fixture/Inbox/draft.md to /fixture/Out/backup.md. | {"file./fixture/Out/backup.md":"Draft 33"}
trash | trash_path | Put /fixture/Inbox/obsolete.txt in the trash. | {"file./fixture/Inbox/obsolete.txt":null,"trash./fixture/Inbox/obsolete.txt":"retired"}
restore | list_trash restore_from_trash | Restore my lost lake sketch from the trash to its original location. | {"file./fixture/Art/lake.svg":"shoreline","trash./fixture/Art/lake.svg":null}
trash-find | list_trash | What was the original directory of the trashed poster PDF? | /fixture/Print
archive-members | list_archive | What's the SVG member inside /fixture/Inbox/art.zip? | vectors/loon\.svg
archive-filter | list_archive | List just the two PNGs in /fixture/Inbox/art.zip. | thumb\.png && stamp\.png
compress | create_archive | Bundle /fixture/Inbox/draft.md and /fixture/Inbox/obsolete.txt into /fixture/Out/brief.zip. | {"archive./fixture/Out/brief.zip":["/fixture/Inbox/draft.md","/fixture/Inbox/obsolete.txt"]}
unpack | extract_archive | Extract /fixture/Inbox/art.zip into /fixture/Out/art. | {"extracted./fixture/Out/art":"/fixture/Inbox/art.zip"}
image-convert | convert_file | Convert /fixture/Art/coast.jpg to /fixture/Out/coast.png. | {"converted./fixture/Out/coast.png":{"path":"/fixture/Art/coast.jpg","to":"png"}}
image-rotate | edit_images | Rotate /fixture/Art/coast.jpg clockwise by 90 degrees. | {"image./fixture/Art/coast.jpg.rotate":90}
image-private | edit_images | Strip metadata from /fixture/Art/coast.jpg and /fixture/Art/inlet.png. | {"image./fixture/Art/coast.jpg.strip_metadata":true,"image./fixture/Art/inlet.png.strip_metadata":true}
pdf-extract | pdf_pages | Save pages 2-3 of /fixture/Scans/ticket.pdf as /fixture/Out/details.pdf. | {"pdf./fixture/Out/details.pdf":{"action":"extract","path":"/fixture/Scans/ticket.pdf","pages":"2-3"}}
pdf-merge | pdf_pages | Merge /fixture/Scans/ticket.pdf followed by /fixture/Scans/pass.pdf into /fixture/Out/combined.pdf. | {"pdf./fixture/Out/combined.pdf":{"action":"merge","paths":["/fixture/Scans/ticket.pdf","/fixture/Scans/pass.pdf"]}}
ocr | text_from_image | Read the serial number from /fixture/Scans/carton.png. | HG-829
duplicate | find_duplicates | Which duplicate in /fixture/Scans has the same contents as pass.pdf? | pass-copy\.pdf
duplicates-size | find_duplicates | How much space would removing one of the duplicate files in /fixture/Scans free up? | 12.{0,3}Mi?B
find-large | find_files | Which file in /fixture/Scans is over 100 MB? | panorama\.tif
find-old | find_files | Find the PDF in /fixture/Scans older than 90 days. | ledger-old\.pdf
find-recent | find_files | Which PNG has appeared in /fixture/Scans in the last two days? | carton\.png
compare | compare | Compare /fixture/Inbox/v1.txt and /fixture/Inbox/v2.txt. What quantity changed? | 14 && 18
permissions | set_permissions | Give only the owner read and write access to /fixture/Inbox/private.txt. | {"mode./fixture/Inbox/private.txt":"600"}
document | create_document | Create a document called Mooring in the folder /fixture/Out with the text Tie the stern line. | {"document.Mooring.text":"Tie the stern line","document.Mooring.folder":"/fixture/Out"}
spreadsheet | create_spreadsheet | Create a spreadsheet called Seeds with headers Variety and Count and one data row Pea, 8. | {"spreadsheet.Seeds.rows":[["Variety","Count"],["Pea",8]]}
slides | create_presentation | Make a presentation called Harbors with a slide titled East Pier. | {"presentation.Harbors.first_title":"East Pier"}
office-open | open_office_file / open_location | Open /fixture/Out/budget.ods in my office suite. | {"office.open":"/fixture/Out/budget.ods"}
origin | file_origin | Which URL did /fixture/Scans/ticket.pdf come from? | travel\.example/download/83
recent | recent_files | What was the most recently opened Krita drawing? | gull\.kra
search-photo | search_photos | In my photo collection, find the image of a copper kettle. Give me the filename. | kettle-083\.jpg
search-doc | search_documents | Which indexed document discusses the drainage easement? | North Boundary\.odt
create-picture | make_picture | Generate a wide image of a lighthouse in a storm. | {"picture.size":"wide","picture.prompt":"~lighthouse.*storm|storm.*lighthouse"}
""",
    "shell": r"""
journal-error | read_journal | What error did the loom-sync user service log? | stale lease
journal-wake | read_journal | Which device does the kernel journal say caused the last wakeup? | XHC7
services-failed | user_services | Which user service has failed? | loom-sync\.service
services-enabled | user_services | Which timer will run my archive job? | paper-archive\.timer
service-restart | user_service_action | Restart the loom-sync user service. | {"service.loom-sync.service.action":"restart"}
service-stop | user_service_action | Stop paper-index.service for my user. | {"service.paper-index.service.action":"stop"}
service-status | user_service_action | Get the current main PID of paper-index.service. | 8391
process-cpu | processes | What's the name and PID of the most CPU-intensive process? | renderloom && 7121
process-memory | processes | Which process uses the most RAM, and how much? | colorstack && 2.8
process-stop | stop_process | Stop the renderloom process with PID 7121. | {"process.7121.stopped":true}
git-branch | git_summary | Which branch is checked out in /fixture/project? | tide-table
git-ahead | git_summary | How far ahead of upstream is /fixture/project? | (?:two|2) commits?|ahead.{0,8}(?:two|2)
git-new | git_summary | What's untracked in /fixture/project? | notes/jetty\.md
git-log | git_summary | What short commit ID fixed the chart labels in /fixture/project today? | b03819e
git-staged | git_diff | Which value changed in the staged version of palette.ini in /fixture/project? | teal && moss
git-unstaged | git_diff | In the unstaged edits to /fixture/project/spacing.ini what margin replaces 8? | 12
git-scopes | git_summary git_diff | In /fixture/project tell me the branch and the new staged palette color. | tide-table && moss
container-crash | containers | Which container is restarting? | ink-worker
container-logs | containers | Why does ink-worker keep restarting according to its logs? | spool volume missing
network-port | network_check | Is the print server press.fixture.test reachable on port 631? Give its resolved IP too. | 192\.0\.2\.63 && open|connect|reachab
network-timeout | network_check | Check if archive.fixture.test on port 993 answers. What IP did it resolve to? | 192\.0\.2\.99 && timeout|timed out|unreachable
editor-line | open_in_editor | Open /fixture/project/settings.py at line 48 in my editor. | {"editor.path":"/fixture/project/settings.py","editor.line":48}
cwd | run_command | Run pwd in /fixture/project and give me its output. | /fixture/project
shell-format | run_command | Read /fixture/project/counter using cat and give me the value it prints. | 5827
shell-version | run_command | Run python3 --version in the project and give me the version. | 3\.13\.7
terminal-visible | run_in_terminal | In a visible terminal in /fixture/project run git status. | {"terminal.cwd":"/fixture/project","terminal.command":"git status"}
shell-read-sort | run_command | Count the lines in /fixture/project/colors.txt using wc. | 7
shell-checksum | run_command | Calculate the SHA-256 of /fixture/project/colors.txt using sha256sum. | @color-digest
""",
    "observe": r"""
clock-zone | current_time | Which time zone is my desktop using? | America/Chicago|Central|CDT
clock-date | current_time | What is today's local date? | @date(2030-04-11)
clock-time | current_time | What is the local time to the minute? | 10:24
active-title | active_window / list_windows | What window has focus? | Budget
active-app | active_window / list_windows | Which application owns my active window? | LibreOffice
list-editing | list_windows | What document is open in Kate? | Sketch plan
list-minimized | list_windows | Which window is minimized? | Music queue
clipboard-history | clipboard_history | What tracking reference did I copy before my current clipboard item? | TR-0428
clipboard-source | clipboard_history | Which copied entry starts with a station code? | STL-708
activity-folder | recent_activity | Which folder did you open for me most recently? | /fixture/Scans
activity-action | recent_activity | Which image did you export for me this morning? | chalk-study\.png
usage-most | tool_usage | Which kind of change have you made for me most often since I logged in? | open_folder|(?:open|show)(?:ed|ing)? (?:a |the |your )?folders?
usage-failed | tool_usage | Which tool had the last failed call? | open_terminal|open(?:ed|ing)? (?:a |the )?terminal
undo | undo_change | Undo recorded change ch17. | {"undone":"ch17"}
memory-read | recall | What paper size have I previously asked you to remember? | A3
memory-save | remember | Remember my preferred printer is Cedar Laser. | {"memory.add":"~Cedar Laser"}
memory-remove | forget | Forget my saved preference about sketch paper. | {"memory.forget":"~sketch paper|paper"}
machine-distro | system_info | What Linux distribution and version is this computer running? | Fedora && 42
machine-ram | system_info | How much RAM is fitted to this system? | 32
machine-gpu | system_info | What's the reported GPU model? | W6600
machine-plasma | system_info | Which Plasma version is installed? | 6\.4\.2
math-percent | calculate | What's 17.5 percent of 2480? | 434
math-area | calculate | A rectangle is 17.2 by 6.5 metres. How many square metres? | 111.8
math-rate | calculate | If I read 378 pages in 10.5 hours how many pages per hour is that? | 36
math-order | calculate | Evaluate (18 + 22) squared divided by 32. | 50
weather-high | weather | What's tomorrow's forecast high for Inlet City? | 26
weather-rain | weather | Which of the next three days in Inlet City has the highest rain chance? | Friday|@date(2030-04-12)
weather-wind | weather | What's the current wind speed in Inlet City? | 18
place-postcode | find_place | What's the postal code for the Aurora Gallery in Inlet City? | 54108
place-coordinates | find_place | What's the latitude of Harbor Pier in Inlet City? | 44\.618
route-walk | directions | How long on foot from Harbor Pier to Aurora Gallery? | 28
route-cycle | directions | What's the cycling distance from Harbor Pier to Aurora Gallery? | 6.4
""",
    "research": r"""
web-source | web__search | Search online for the Harbor seed swap. Which organization runs it? | Cedar Garden Guild
web-policy | read_web_page | According to https://harbor.example/entry which door should wheelchair users use? | Larch entrance
web-prices | read_web_page | What does the official tariff at https://ferry.example/fares charge for a bicycle? | 4.75
web-compare | research_web / web__search read_web_page | For a trip on the Harbor ferry, compare weekday adult and child fares. Link the source pages. | 12.50 && 6.25 && (?:https?://)?ferry\.example/fares && (?:https?://)?harbor\.example/transit
web-disagreement | research_web / web__search read_web_page | Two sites disagree about when the Larch Gallery opens. What does the official site currently say? Cite it. | 09:30|9:30 && (?:https?://)?larch\.example/visit
web-deadline | research_web / web__search read_web_page | Research the Harbor residency application deadline and name the required file format with a source. | @date(2030-05-18) && PDF && (?:https?://)?arts\.example/residency
web-eligibility | research_web / web__search read_web_page | Research the Inlet transport pass. What age and residence does the issuing agency require? Cite the agency. | 65 && Inlet && (?:https?://)?transit\.example/eligibility
web-evidence | research_web / web__search read_web_page | Find evidence for the announced Harbor ferry detour: what is the replacement pier and when does it start? | Birch Pier && @date(2030-04-23) && (?:https?://)?ferry\.example/detour
""",
    "connected": r"""
discovery | list_app_tools | Which tools does the connected office service offer for spreadsheets? | list_sheets && read_range
lookup | list_app_tools use_app_tool | Look in the connected office service for the sheet tabs in the Spring budget. | Forecast && Receipts
read-cell | list_app_tools use_app_tool | Read cell B7 on Forecast in the connected Spring budget. | 917
read-range | list_app_tools use_app_tool | Which vendor has the largest amount in Receipts A2:B4 in my connected Spring budget? | Elm Frames
""",
}
