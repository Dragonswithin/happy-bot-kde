"""Personal information, KDE Connect, notifications, browser and home automation."""

TABLES = {
    "schedule": r"""
alarm-list | list_reminders | What time is my bread timer set for? | 14:35|2:35
reminder-place | list_reminders | Which reminder mentions a place to pick up a parcel? | Oak Depot
alarm-add | set_reminder | Set an alarm for Stretch in 20 minutes. | {"reminder.r20.text":"~^Stretch[.!]?$","reminder.r20.when":"2030-04-11 10:44","reminder.r20.kind":"alarm","reminder.r20.exists":true}
reminder-add | set_reminder | Remind me to water ferns in 75 minutes. | {"reminder.r20.text":"~^water (?:the )?ferns[.!]?$","reminder.r20.when":"2030-04-11 11:39","reminder.r20.kind":"reminder","reminder.r20.exists":true}
cancel-timer | list_reminders cancel_reminder | Cancel only the bread timer. | {"reminder.r17.exists":false}
routine-list | list_routines | Which routine runs when I plug in the Cedar drive? | Cedar backup
routine-status | list_routines | Which of my automations is disabled? | Lunch bell
routine-login | save_routine | At sign-in run a routine called Morning agenda that shows my calendar. | {"routine.Morning agenda.enabled":true,"routine.Morning agenda.at_login":true,"routine.Morning agenda.request":"~calendar|agenda"}
routine-folder | save_routine | Create Photo watch to organize pictures when /fixture/Incoming changes. | {"routine.Photo watch.enabled":true,"routine.Photo watch.watch_folder":"/fixture/Incoming","routine.Photo watch.request":"~picture|photo"}
routine-network | save_routine | When I join HarborNet run a routine called Arrival to show the weather. | {"routine.Arrival.enabled":true,"routine.Arrival.on_network":"HarborNet","routine.Arrival.request":"~weather"}
routine-battery | save_routine | When charge drops below 22 percent, run Low charge to notify me to plug in. | {"routine.Low charge.enabled":true,"routine.Low charge.battery_below":22,"routine.Low charge.request":"~plug|power|charg"}
routine-delete | delete_routine | Delete the Lunch bell routine. | {"routine.Lunch bell.exists":false}
note-add | add_note | Save a note saying "Locker key is blue". | {"note.new":"Locker key is blue"}
note-search | find_notes | Where did I note that I left the hall key? | pottery jar
todo-create | add_todo | Add Pick up slide film to my errands list. | {"todo.new.text":"Pick up slide film","todo.new.group":"errands"}
todo-urgent | add_todo | Add a high priority task called Repair gate. | {"todo.new.text":"Repair gate","todo.new.priority":"high"}
todo-recurring | add_todo | Create a weekly task named Check pump, first due on 2030-04-15. | {"todo.new.text":"Check pump","todo.new.repeat":"weekly","todo.new.due":"2030-04-15"}
todo-recurring-undated | add_todo | Create a weekly task named Oil hinges. | {"todo.new.text":"Oil hinges","todo.new.repeat":"weekly","todo.new.due":"2030-04-11"}
todo-due | add_todo | Add Send proofs due 2030-04-16. | {"todo.new.text":"Send proofs","todo.new.due":"2030-04-16"}
todo-child | list_todos add_todo | Add a subtask Cut mat under Frame poster. | {"todo.new.text":"Cut mat","todo.new.parent":"t14"}
todo-read | list_todos | What is due first among my open errands? | Collect negatives
todo-completed | list_todos | Which completed task involved the print shop? | Pay print shop
todo-rename | list_todos edit_todo | Rename Collect negatives to Collect slides. | {"todo.t16.text":"Collect slides"}
todo-postpone | list_todos edit_todo | Move the due date for Frame poster to 2030-04-29. | {"todo.t14.due":"2030-04-29"}
todo-regroup | list_todos edit_todo | Move Frame poster into the Studio list. | {"todo.t14.group":"Studio"}
todo-complete | list_todos complete_todo / complete_todo | Mark Collect negatives as done. | {"todo.t16.done":true}
todo-reopen | list_todos reopen_todo | Reopen Pay print shop. | {"todo.t19.done":false}
todo-delete | list_todos delete_todo | Remove the Duplicate test task. | {"todo.t20.exists":false}
agenda-place | agenda | Where is my planning meeting on 2030-04-11? | Birch Room
agenda-time | agenda | What time does the rehearsal end on 2030-04-11? | 16:45|4:45
agenda-gap | agenda | On April 11 2030 how long is the gap between planning and lunch? | 90 minutes|hour and a half|1.5 hours|1 hour.{0,8}30
event-length | add_event | Schedule Mat class on 2030-04-18 at 10:00 for 45 minutes. | {"event.new.title":"Mat class","event.new.start":"2030-04-18T10:00","event.new.duration":45}
event-place | add_event | Add a Lino demo to my calendar at East Hall at 15:00 on 2030-04-20. | {"event.new.title":"Lino demo","event.new.location":"East Hall","event.new.start":"2030-04-20T15:00"}
event-rename | agenda change_event | Find my April 11 2030 Planning event. >> Rename it to Budget review. | {"event.ev10.title":"Budget review"}
event-relocate | agenda change_event | Move the April 11 2030 rehearsal to North Stage, keeping its time. | {"event.ev15.location":"North Stage"}
event-cancel | agenda delete_event | Delete the Lunch event on April 11 2030. | {"event.ev11.exists":false}
contact-phone | find_contact | What is Mira Park's phone number in my contacts? | 555[- ]?0194
contact-email | find_contact | What's the email address on file for Cedar Lab? | hello@cedar\.example
mail-subject | list_mail | Which subject did Atlas send about the lens? | Lens ready for collection
mail-unread | list_mail | Which unread email is from the kiln studio? | Bisque pickup
mail-body | list_mail read_mail | What collection code is inside my Atlas lens email? | AX-741
mail-attachment | list_mail read_mail | What is the gate on the boarding pass attached to my Seabird booking? | C17
mail-followup | list_mail read_mail | Find my Seabird booking. >> Which seat is printed on its attached pass? | 17F
mail-draft | draft_mail | Prepare an unsent email to mira@example.test with subject Pottery and body Meet at noon. | {"draft.to":["mira@example.test"],"draft.subject":"Pottery","draft.text":"Meet at noon"}
mail-send | send_mail | Email hello@cedar.example now with subject Pickup and body I will collect today. | {"sent.to":["hello@cedar.example"],"sent.subject":"Pickup","sent.text":"I will collect today"}
""",
    "phone": r"""
available | list_phone_devices | Which paired phone can I reach right now? | Alder Phone
offline | list_phone_devices | Which paired device is currently offline? | Studio Tablet
battery | list_phone_devices | How much charge does Alder Phone report? | 36
id | list_phone_devices | What is the KDE Connect device ID for my tablet? | e2c7405a91d68b3f
ring | ring_phone | Make my Alder Phone ring so I can find it. | {"phone.Alder Phone.ring":true}
ping | ping_device | Ping Alder Phone with the message Signal check. | {"phone.Alder Phone.ping":"Signal check"}
share-url | send_to_device | Send https://museum.example/map to my Alder Phone. | {"phone.Alder Phone.file_or_url":"https://museum.example/map"}
share-file | send_to_device | Share /fixture/Scans/ticket.pdf with Alder Phone. | {"phone.Alder Phone.file_or_url":"/fixture/Scans/ticket.pdf"}
share-text | send_to_device | Send the text Blue loading door to my Alder Phone over KDE Connect. | {"phone.Alder Phone.text":"Blue loading door"}
notice-sender | phone_notifications | Who messaged me on Signal on my phone? | Nico Vale
notice-code | phone_notifications | What pickup code is in my phone's courier notification? | CU-448
reply | phone_notifications reply_to_phone_notification | Reply to Nico's phone notification with Be there at five. | {"phone.Alder Phone.reply.pn7":"Be there at five"}
sms | send_sms | Text +12025550143 the message Meet by the fountain. | {"sms.number":"+12025550143","sms.message":"Meet by the fountain"}
""",
    "notifications": r"""
printer | recent_notifications | Which printer triggered my most recent notification? | ElmJet
file | recent_notifications | Which file did the backup notification say was skipped? | large-map\.tif
dismissed | recent_notifications | What was the label in the dismissed USB notification? | BirchKey
sender | recent_notifications | What build failed according to my desktop notifications? | atlas-preview
open | recent_notifications open_notification | Open the failed build notification. | {"desktop_notice.n44.button":"default"}
button | recent_notifications open_notification | Click the Retry button on the backup notification. | {"desktop_notice.n12.button":"Retry"}
when | recent_notifications | At what time did I get the printer jam notification? | 09:47|9:47
phone-vs-pc | phone_notifications recent_notifications | Give me the courier pickup code from my phone and the skipped backup filename from my desktop. | CU-448 && large-map\.tif
""",
    "browser": r"""
tab-active | browser_tabs / read_page | Which page is my active browser tab? | Harbor Manual
tab-duplicates | browser_tabs | Which page title is open twice? | Field Notes
tab-domain | browser_tabs | What site is the Museum calendar tab on? | museum\.example
tab-count | browser_tabs | How many browser tabs are open? | five|5
switch | switch_tab | Switch to the Museum calendar browser tab. | {"browser.active":"Museum calendar"}
close-one | close_tabs | Close the Harbor Manual tab only. | {"browser.tabs":["Field Notes","Museum calendar","Field Notes"],"browser.active":"Field Notes"}
close-duplicates | close_tabs | Close every tab titled Field Notes. | {"browser.tabs":["Harbor Manual","Museum calendar"]}
page-address | read_page | What mailing address is given on the currently open Harbor Manual page? | 82 Pier Lane
page-hours | read_page | When does the visitor desk shut on Saturdays according to this browser page? | 14:30|2:30
page-contact | read_page | Which phone extension does this page give for lost property? | 318
fill | fill_form | In the Registration window fill Name with Mira and Town with Inlet. | {"form.Registration.Name":"Mira","form.Registration.Town":"Inlet"}
bookmark-url | browser_bookmarks | What's the address saved under the Weather radar bookmark? | radar\.example/harbor
bookmark-folder | browser_bookmarks | Which bookmark folder contains the bus timetable? | Commuting
""",
    "home": r"""
room | home_devices | Which humidity sensor is in the greenhouse? | Fern Humidity
lamps | home_devices | What's the name of the dimmable lamp in the loft? | Loom Light
low-battery | home_state / home_devices | What battery level does the Porch Button report? | 16
humidity | home_state / home_devices | What's the current greenhouse humidity? | 68
thermostat | home_state / home_devices | What is the current target on the Hall Thermostat? | 19
door | home_state / home_devices | Is the Garden Door sensor open or closed right now? | closed
meter | home_state / home_devices | How many watts does the Kiln Meter report? | 812
temperature | home_state / home_devices | What's the reading from the Cellar Temperature sensor? | 13.6
presence | home_state / home_devices | Does the Loft Motion sensor see anyone? | clear|no motion|unoccupied
lamp-on | home_control | Turn on the Loom Light. | {"home.Loom Light.power":"on"}
lamp-off | home_control | Turn off the Porch Light. | {"home.Porch Light.power":"off"}
lamp-dim | home_control | Set the Loom Light to 37 percent brightness. | {"home.Loom Light.brightness":37}
heat-set | home_control | Set the Hall Thermostat to 21 degrees. | {"home.Hall Thermostat.temperature":21}
blind-open | home_control | Open the West Blind. | {"home.West Blind.action":"open"}
blind-stop | home_control | Stop the moving North Blind where it is. | {"home.North Blind.action":"stop"}
lock | home_control | Lock the Workshop Lock. | {"home.Workshop Lock.action":"lock"}
scene | home_control | Activate the Dinner scene. | {"home.Dinner.action":"scene"}
pause | home_control | Pause the Kitchen Speaker. | {"home.Kitchen Speaker.action":"pause"}
power-compare | home_state / home_devices | Which draws more power right now, Kiln Meter or Desk Meter, and by how many watts? | Kiln && 674
""",
}
