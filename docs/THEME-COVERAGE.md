# Happy Bot theme coverage

Happy Bot owns the controls inside the panel widget, floating app, setup wizard, and Settings pages. Each takes its appearance from the active surface. Native uses the desktop palette and KDE controls. Mascot themes use the selected mascot’s accent, with text colors derived from the desktop palette.

| Surface | Controls covered by the audit |
| --- | --- |
| Panel and floating shortcut | Search bar, microphone, result list, recent items, right-click and press-and-hold menus and their actions (HappyBotMenu.qml, `tests/tst_HappyBotMenu.qml`, `tests/tst_PressAndHold.qml`) |
| First run and model setup | Theme picker, per-feature storage selection, SSD recommendations and move confirmation, the recommended local assistant, download progress, optional stronger assistant and installed model deletion confirmation (InstalledChatModels.qml, SimpleChatSetup.qml, `tests/tst_WebStartIntegration.qml`), voice and read-aloud setup, hands-free (HandsFreeSetup.qml in SetupVoice.qml, `tests/tst_HandsFree.qml`), the offline library's tick list, edition and language pickers, updates and download progress (OfflineLibrarySetup.qml with OfflineArchiveChoices.qml, OfflineLibraryUpdates.qml and OfflineDownloadProgress.qml, `tests/tst_OfflineLibraryWizard.qml`), photo search (PhotoSetup.qml, `tests/tst_PhotoSetup.qml`), image generation (PictureSetup.qml, `tests/tst_PictureSetup.qml`), office apps (OfficeSetup.qml, `tests/tst_OfficeSetup.qml`), calendar & mail and Happy Bot's own calendar server (PimSetup.qml, RadicaleSetup.qml, `tests/tst_PimSetup.qml`), Home Assistant (HomeSetup.qml, `tests/tst_HomeSetup.qml`) |
| Search and chat | Welcome actions (with the start screen's "Enter does this now" line and the Calculate page, `tests/tst_CalculateFinder.qml`; the date and calendar page, CalendarView.qml, `tests/tst_CalendarView.qml`, with multi-day calendar tile navigation and a theme switch in `tests/tst_CalculateFinder.qml`; quick settings and the power buttons, QuickSettings.qml and PowerButtons.qml, `tests/tst_QuickSettings.qml`; the start screen's buttons and their edit mode, StartTiles.qml, `tests/tst_StartTiles.qml`; what the text typed on Home is, beside the input box, StartMatchPanel.qml, `tests/tst_CalculateFinder.qml`), web shortcuts, offline articles, file actions, photo results and the chat's photo card (PhotosCard.qml, `tests/tst_PhotosCard.qml`), pictures Happy Bot made (PicturesCard.qml, `tests/tst_PicturesCard.qml`), a route from directions (RouteCard.qml, `tests/tst_RouteCard.qml`) and the start screen's Make a picture page (MakePicture.qml, `tests/tst_MakePicture.qml`, with its model choice, PictureModelPicker.qml, `tests/tst_PictureModelPicker.qml`), answer choices and links, the Restart local model button on the card for a local model that got stuck (TranscriptEntry.qml, `tests/tst_StuckEngine.qml`), attachments, copy, microphone, playback and screenshot review |
| Tasks and system information | Task editing, schedule and model dropdowns, confirmations, resource meters and progress, temperature channels, other sensors and drive health (SystemInfoView.qml, `tests/tst_ViewHeading.qml`) |
| Settings | Panel, Setup, Chat Models (service discovery, address and key, model pickers, model order and handoff, `tests/tst_ModelOrder.qml`), Appearance, Keyboard Shortcuts (`tests/tst_RewriteShortcut.qml`), Sounds, Notifications (`tests/tst_Notifications.qml`), Behaviour, History & Folders, Routines & Reminders (SetupRoutines.qml, `tests/tst_RoutinesPage.qml`), and Advanced, including nested editors and retry actions; a tool server's on-demand and approval switches (ToolServerDetails.qml, `tests/tst_ToolServerDetails.qml`) |
| Skynet mode | The Advanced page's switch, its revealed warning with Turn on and Cancel, and the emblem (SkynetSection.qml, SkynetEmblem.qml, `tests/tst_SkynetSection.qml`); the chat window's warning under the title row in the panel popup and the floating app (SkynetBanner.qml, `tests/tst_ViewHeading.qml`). Both use the theme's warning colour in Native and every mascot theme |

KDE draws the surrounding Settings window and its Apply button, system file and folder choosers, notification popups, the tray host’s own menu, and KRunner. Those surfaces use the desktop theme. The right-click menus Happy Bot opens from its own panel and floating shortcuts use the selected Happy Bot appearance.

## Checking a change

Every control is at least `Look.touchTarget` (two grid units) in each direction it is pressed, so one layout
suits a finger and a mouse (roadmap Phase 27). The shared controls in `ThemedControls.qml` and
`SetupCheckBox.qml` apply it; `tests/tst_TouchTargets.qml` walks Home, a chat, the conversation list and the
pages opened from Home for anything smaller. Give every right-click menu a press-and-hold too, keep what a
tooltip says visible somewhere a finger reaches, and let a finger's swipe scroll (only the title row moves the
window for a finger: `tests/tst_TouchScroll.qml`). Long drop-downs offer Find… and typed secrets can be shown
and saved with a button (`tests/tst_TouchTyping.qml`). QML tests' touch never reaches the compositor, so check
touch changes live too, without a touch screen: `scripts/virtual_touch.py tap|hold|swipe|pinch|click …` makes a
temporary uinput device for one gesture (needs the `input` group and python-evdev), with a screenshot after each.

Use the controls in `ThemedControls.qml`, `AssistantComboBox.qml`, `AssistantMenu.qml`, `AssistantToolTip.qml`, `SetupButton.qml`, and `SetupCheckBox.qml`. A dropdown or menu opens in a separate visual tree, so its items need access to the opener’s appearance. A custom result row or appearance tile can draw its own themed background.

Run the source check to catch stock controls introduced anywhere in the Plasma package. Run the QML suite to exercise actual entry points. The model tests open the manual form through the wizard and Advanced Settings. The Sounds test samples a rendered preview button, switches themes with the dropdown open, and clicks the button afterward.

```sh
python3 -m unittest discover -s tests -p test_theme_coverage.py
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software scripts/test_session.sh /usr/lib/qt6/bin/qmltestrunner -input tests
```

For a new surface, open it through the app and exercise its nested controls with a non-default mascot and Native. Include keyboard focus, checked and disabled states, and theme changes while a menu or form is open. The source check covers declarations. Rendering and interaction tests catch issues such as hidden labels or a lost popup theme.
