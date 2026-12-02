// SPDX-License-Identifier: MIT
// Every control on Happy Bot's main pages is big enough for a finger (Look.qml `touchTarget`; roadmap Phase 27,
// one layout for mouse and touch): Home, a chat, the conversation list, the calendar, Quick settings, Tasks,
// System info and Make a picture, walked with touchTargets.js; and "Fix selected text" is reachable from a Home
// button, not only its keyboard shortcut. The daemon is a recording fake; nothing is sent.
import QtQuick
import QtTest
import "../plasmoid/io.github.dragonswithin.happybot/contents/ui" as HappyBot
import "../plasmoid/io.github.dragonswithin.happybot/contents/ui"
import "touchTargets.js" as Touch

Item {
    id: page
    width: 900
    height: 1400
    function i18n(text, ...values) {
        return text.replace(/%(\d+)/g, (match, number) => values[number - 1] ?? match);
    }
    function i18np(one, many, count) { return (count === 1 ? one : many).replace("%1", count); }
    function i18nc(context, text, ...values) { return i18n(text, ...values); }
    property var sent: []  // every path the view asked the fake daemon for

    HappyBot.ResultsView {
        id: view
        heightInGridUnits: 30
        session: HappyBot.AssistantSession {
            id: session
            function request(method, path, body, success, failure) {
                page.sent.push(path);
                if (path === "/selection?fresh=1") success({ok: true, text: "teh cat", window: "w1", app: "Kate", title: "", terminal: false});
                else if (path.indexOf("/calendar/events") === 0) success({ok: true, set_up: true, events: []});
                else if (path === "/calendar/clocks") success({ok: true, clocks: [], limit: 4});
                else if (path === "/quick-settings") success({ok: true, volume: {percent: 40, muted: false},
                    brightness: {percent: 70}, wifi: {on: true, network: "Home"}, bluetooth: {on: true},
                    dnd: {on: false}, night_light: {on: false},
                    power_profile: {current: "balanced", choices: ["performance", "balanced", "power-saver"]},
                    keyboard: {layouts: [{short: "us", name: "English (US)"}], current: 0}, battery: null});
                else if (path === "/tasks") success({ok: true, tasks: [
                    {id: "t1", text: "Water the plants", done: false, priority: "none", repeat: "none", group: "", parent: ""},
                    {id: "t2", text: "Repot the fern", done: false, priority: "high", repeat: "none", group: "", parent: "t1"}]});
                else if (path === "/pictures") success({ok: true, enabled: true, service: "local", model: "a",
                    local: {model: "a", models: [{id: "a", title: "Model A", edits: true, downloaded: true, fits: true,
                                                  download_gb: 0, about: ""}]}});
                else if (path === "/pictures/make") success({ok: true, state: "idle", pictures: []});
            }
        }
    }

    TestCase {
        name: "TouchTargets"
        when: windowShown

        function init() {
            session.stopFinding();
            view.historyOpen = false;
            session.entries.clear();
            session.history = [];
            session.ui = Object.assign({}, session.ui, {
                start_screen: ["files", "web", "calculate", "help", "calendar", "quick", "tasks", "system", "pictures"],
                start_screen_places: {}, start_field: true, start_model_picker: true, start_greeting: true});
        }

        function check(where) {
            wait(100);  // let the page lay out
            const small = Touch.tooSmall(view, Look.touchTarget);
            if (small.length)
                console.log(where + ": " + small.join("; "));
            compare(small, [], where);
        }

        function test_pages_data() {
            return [
                {tag: "home", open: () => {}},
                {tag: "chat", open: () => { session.appendEntry("user", "Hello"); session.appendEntry("assistant", "Hi there."); }},
                {tag: "conversation list", open: () => {
                    session.history = [{id: "c1", title: "A chat", updated: 1}, {id: "c2", title: "Another", updated: 2, pinned: true}];
                    view.historyOpen = true;
                }},
                {tag: "calendar", open: () => session.showCalendar()},
                {tag: "quick settings", open: () => session.showQuickSettings()},
                {tag: "tasks", open: () => session.showTasks()},
                {tag: "system info", open: () => session.showSystemInfo()},
                {tag: "make a picture", open: () => session.showPictures("")},
            ];
        }
        function test_pages(data) {
            data.open();
            check(data.tag);
        }

        // "Fix selected text" without its keyboard shortcut: a Home button reads the selection now.
        function test_fix_selected_text_from_home() {
            session.ui = Object.assign({}, session.ui, {start_screen: ["files", "fix"]});
            page.sent = [];
            const button = findChild(view, "startTile-fix");
            tryVerify(() => button && button.visible && button.width > 0);
            mouseClick(button);
            tryVerify(() => page.sent.indexOf("/selection?fresh=1") >= 0);
            verify(view.fixVisible);
            session.selectionFix.stop();
        }
    }
}
