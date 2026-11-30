// SPDX-License-Identifier: MIT
import QtQuick
import QtTest
import "../plasmoid/io.github.dragonswithin.happybot/contents/ui" as HappyBot

Item {
    width: 680
    height: 1100
    function i18n(text) { return text }

    QtObject {
        id: store
        property var settings: ({voice: {base_url: "http://localhost:1234/v1", language: "de", enabled: true}, agent: {}, ui: {}})
        property bool passes: false
        property var client: ({request: function(method, path, body, ok, fail) {
            if (path === "/voice/check" && store.passes) ok({ok:true});
            else fail({code:"not_found", error:"Service unavailable"});
        }})
        function save(change, done) {
            const copy = JSON.parse(JSON.stringify(settings));
            change(copy);
            settings = copy;
            done();
        }
    }
    HappyBot.SetupVoice {
        id: voice
        width: parent.width
        page: store
        options: ({speech_model:"base", package_hint:"fedora", whisper_cli:false})
    }
    TestCase {
        name: "SpeechSetup"
        when: windowShown
        function test_failed_discovery_opens_working_recovery() {
            const options = findChild(voice, "speechSetupHelp")
            verify(!options.checked)
            voice.find()
            verify(options.checked)
            verify(findChild(voice, "chooseSpeechModel").visible)
            voice.useLocalFile("/tmp/example.bin")
            compare(store.settings.voice.input_engine, undefined)
            store.passes = true
            voice.useLocalFile("/tmp/example.bin")
            compare(store.settings.voice.input_engine, "whisper_cli")
            compare(store.settings.voice.whisper_model, "/tmp/example.bin")
            compare(store.settings.voice.language, "de")
            verify(store.settings.voice.enabled)
        }
    }
}
