// SPDX-License-Identifier: MIT
import QtQuick
import QtTest
import "../plasmoid/io.github.dragonswithin.happybot/contents/ui" as HappyBot

Item {
    id: root
    width: 520
    height: 610

    function i18n(text, first, second) {
        return String(text).replace("%1", first).replace("%2", second);
    }

    HappyBot.FileResults {
        id: view
        anchors.fill: parent
        query: "plasma"
        session: QtObject {
            property string finder: "web"
            property bool showingRecent: false
            property string searchError: ""
            property string searchErrorCode: ""
            property bool finding: true
            property bool searching: false
            property string searchedText: "plasma"
            property var webStartData: ({ sites: [{host: "kde.org", pinned: true}] })
            property var hits: [
                {kind: "quick", title: "Plasma handbook", subtitle: "Bookmark · docs.kde.org · Firefox",
                 icon: "bookmarks", site_host: "docs.kde.org", action: {type: "bookmark", target: "https://docs.kde.org/plasma"}},
                {kind: "quick", title: "Plasma", subtitle: "Visited · kde.org · Chromium", icon: "internet-web-browser",
                 site_host: "kde.org", action: {type: "visited", target: "https://www.kde.org/plasma-desktop/"}},
                {kind: "link", title: "Plasma news", location: "https://www.kde.org/news/", source: "web", site_host: "kde.org",
                 snippet: "News about the Plasma desktop. ".repeat(12)},
                {kind: "article", source: "library", archive: "wikipedia_en_all_nopic", shelf: "Wikipedia", title: "Plasma",
                 location: "Plasma", snippet: "An article in Wikipedia."}
            ]
            property var lastChange: null
            property var removed: null
            function removeRecent(hit) { removed = hit; }
            function changeWebSite(url, action) { lastChange = {url, action}; }
        }
    }
    SignalSpy { id: links; target: view; signalName: "fileActionRequested" }
    SignalSpy { id: opens; target: view; signalName: "resultActivated" }

    TestCase {
        name: "WebResultSites"
        when: windowShown
        function row(index) { return findChild(view, "resultRow-" + index); }
        function menu() { return findChild(view, "webResultMenu"); }
        function childWithText(item, text) {
            if (item.text === text && item.visible) return item;
            for (const child of item.children) {
                const match = childWithText(child, text);
                if (match) return match;
            }
            return null;
        }
        function init() {
            view.session.finder = "web";
            view.session.lastChange = null;
            view.session.removed = null;
            view.selectedIndex = -1;
            links.clear();
            opens.clear();
            waitForRendering(view);
        }

        function test_removeRecentFileChip() {
            const hits = view.session.hits;
            const file = {kind: "file", title: "Report", location: "/home/user/Report.txt"};
            view.session.hits = [file, hits[1]];
            view.session.showingRecent = true;
            const chip = findChild(view, "recentChip-0");
            tryVerify(() => chip && chip.width > 0);
            mouseClick(chip, 12, 12, Qt.RightButton);
            const recentMenu = findChild(view, "recentEntryMenu");
            tryCompare(recentMenu, "opened", true);
            mouseClick(recentMenu.itemAt(0));
            compare(view.session.removed, file);
            compare(opens.count, 0);
            view.session.showingRecent = false;
            view.session.hits = hits;
        }

        function test_removeVisitedWebsite() {
            mouseClick(row(1), 14, 14, Qt.RightButton);
            tryCompare(menu(), "opened", true);
            const remove = childWithText(menu().contentItem, "Remove from recent");
            verify(!!remove);
            waitForRendering(view);
            mouseClick(remove);
            tryVerify(() => view.session.removed !== null);
            compare(view.session.removed.action.target, view.session.hits[1].action.target);
            compare(opens.count, 0);
        }

        function test_rightClickBookmarkPin() {
            mouseClick(row(0), 14, 14, Qt.RightButton);
            tryCompare(menu(), "opened", true);
            compare(menu().itemAt(0).text, "Pin site");
            mouseClick(menu().itemAt(0));
            compare(view.session.lastChange, { url: view.session.hits[0].action.target, action: "pin" });
            compare(opens.count, 0);
        }

        function test_keyboardVisitedAndWebActions() {
            view.selectedIndex = 1;
            view.openSelectedMenu();
            tryCompare(menu(), "opened", true);
            compare(menu().itemAt(0).text, "Unpin site");
            mouseClick(menu().itemAt(1));
            compare(view.session.lastChange, { url: view.session.hits[1].action.target, action: "hide" });
            tryCompare(menu(), "visible", false);
            view.selectedIndex = 2;
            view.openSelectedMenu();
            tryCompare(menu(), "opened", true);
            const copy = childWithText(menu().contentItem, "Copy link");
            verify(!!copy);
            mouseClick(copy);
            compare(links.count, 1);
            compare(links.signalArguments[0][0].location, "https://www.kde.org/news/");
            compare(links.signalArguments[0][1], "copy");
        }

        function test_webSnippetWrapsAndAnOfflinePageNamesItsArchive() {
            verify(!!childWithText(row(2), "kde.org"));
            const snippet = childWithText(row(2), view.session.hits[2].snippet);
            verify(!!snippet);
            compare(snippet.maximumLineCount, 2);
            compare(snippet.lineCount, 2);
            verify(!!childWithText(row(3), "Wikipedia · An article in Wikipedia."));
            mouseClick(row(3));
            compare(opens.signalArguments[0][0].kind, "article");
        }

        function test_bookmarkInTheFileFinderHasItsUsualRow() {
            view.session.finder = "files";
            view.selectedIndex = 0;
            view.openSelectedMenu();
            verify(!menu().visible);
            verify(!!childWithText(row(0), "docs.kde.org · Firefox"));
        }
    }
}
