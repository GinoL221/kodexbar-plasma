pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PlasmaComponents

import "../code/CostModel.mjs" as CostModel
import "../code/Translation.mjs" as Translation

// Optional local token-cost estimate for the selected provider. `snapshot` is
// a validated CostModel.normalize() result (or null); this component never
// requests or computes cost itself, and stays absent without a snapshot.
ColumnLayout {
    id: root

    property var snapshot: null
    property string languagePreference: "auto"
    property string accentColor: ""

    readonly property bool hasSnapshot: root.snapshot !== null && root.snapshot !== undefined
    readonly property var dailyEntries: root.hasSnapshot && Array.isArray(root.snapshot.daily) ? root.snapshot.daily : []
    readonly property string primaryModelText: root.hasSnapshot && typeof root.snapshot.primaryModel === "string" ? root.snapshot.primaryModel : ""

    visible: root.hasSnapshot
    Layout.fillWidth: true
    Layout.topMargin: Kirigami.Units.smallSpacing
    spacing: Kirigami.Units.smallSpacing

    function formatUsd(value) {
        return CostModel.formatUsd(value)
    }

    function formatTokensAbbreviated(value) {
        return CostModel.formatTokensAbbreviated(value)
    }

    PlasmaComponents.Label {
        id: costLabel
        objectName: "costLabel"
        visible: root.hasSnapshot
        text: Translation.translate("Cost", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
        font.weight: Font.Medium
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
        Layout.minimumWidth: 0
    }

    GridLayout {
        id: costGrid
        columns: 2
        Layout.fillWidth: true
        columnSpacing: Kirigami.Units.largeSpacing
        rowSpacing: Kirigami.Units.smallSpacing

        // Row 1, Col 1: Today Cost
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 2

            PlasmaComponents.Label {
                text: Translation.translate("Today", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
                color: Kirigami.Theme.disabledTextColor
                font.pointSize: Kirigami.Theme.smallFont.pointSize
                elide: Text.ElideRight
                Layout.fillWidth: true
            }

            PlasmaComponents.Label {
                id: costSessionLabel
                objectName: "costSessionLabel"
                visible: root.hasSnapshot
                text: root.hasSnapshot ? CostModel.formatPrice(root.snapshot.sessionCostUSD, root.snapshot.sessionCostStatus) : ""
                font.weight: Font.Bold
                font.pointSize: Kirigami.Theme.defaultFont.pointSize
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.minimumWidth: 0
            }
        }

        // Row 1, Col 2: Last 30 Days Cost
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 2

            PlasmaComponents.Label {
                text: Translation.translate("Last 30 days cost", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
                color: Kirigami.Theme.disabledTextColor
                font.pointSize: Kirigami.Theme.smallFont.pointSize
                elide: Text.ElideRight
                Layout.fillWidth: true
            }

            PlasmaComponents.Label {
                id: costLast30DaysLabel
                objectName: "costLast30DaysLabel"
                visible: root.hasSnapshot
                text: root.hasSnapshot ? CostModel.formatPrice(root.snapshot.last30DaysCostUSD, root.snapshot.last30DaysCostStatus) : ""
                font.weight: Font.Bold
                font.pointSize: Kirigami.Theme.defaultFont.pointSize
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.minimumWidth: 0
            }
        }

        // Row 2, Col 1: Last 30 Days Tokens
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 2

            PlasmaComponents.Label {
                text: Translation.translate("Last 30 days tokens", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
                color: Kirigami.Theme.disabledTextColor
                font.pointSize: Kirigami.Theme.smallFont.pointSize
                elide: Text.ElideRight
                Layout.fillWidth: true
            }

            PlasmaComponents.Label {
                id: costLast30DaysTokensLabel
                objectName: "costLast30DaysTokensLabel"
                visible: root.hasSnapshot
                text: root.hasSnapshot ? root.formatTokensAbbreviated(root.snapshot.last30DaysTokens) : ""
                font.weight: Font.Bold
                font.pointSize: Kirigami.Theme.defaultFont.pointSize
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.minimumWidth: 0
            }
        }

        // Row 2, Col 2: Recent Tokens
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 2

            PlasmaComponents.Label {
                text: Translation.translate("Recent tokens", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
                color: Kirigami.Theme.disabledTextColor
                font.pointSize: Kirigami.Theme.smallFont.pointSize
                elide: Text.ElideRight
                Layout.fillWidth: true
            }

            PlasmaComponents.Label {
                id: costSessionTokensLabel
                objectName: "costSessionTokensLabel"
                visible: root.hasSnapshot
                text: root.hasSnapshot ? root.formatTokensAbbreviated(root.snapshot.sessionTokens) : ""
                font.weight: Font.Bold
                font.pointSize: Kirigami.Theme.defaultFont.pointSize
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.minimumWidth: 0
            }
        }
    }

    CostHistogram {
        id: costHistogram
        objectName: "costHistogram"
        daily: root.dailyEntries
        languagePreference: root.languagePreference
        accentColor: root.accentColor
        Layout.fillWidth: true
        Layout.topMargin: Kirigami.Units.smallSpacing
    }

    PlasmaComponents.Label {
        id: costPrimaryModelLabel
        readonly property string breakdown: root.hasSnapshot && Array.isArray(root.snapshot.models)
            ? root.snapshot.models.map(function(model) {
                return model.modelName + ": " + CostModel.formatPrice(model.cost, model.costStatus)
                    + " · " + CostModel.formatTokensAbbreviated(model.totalTokens)
            }).join("\n") : ""
        textFormat: Text.PlainText
        Accessible.description: costPrimaryModelLabel.breakdown
        activeFocusOnTab: costPrimaryModelLabel.breakdown.length > 0
        QQC2.ToolTip.visible: costPrimaryModelLabel.breakdown.length > 0
            && (modelHover.hovered || costPrimaryModelLabel.activeFocus)
        QQC2.ToolTip.text: costPrimaryModelLabel.breakdown.replace(/&/g, "&amp;").replace(/</g, "&lt;")
        HoverHandler { id: modelHover }
        objectName: "costPrimaryModelLabel"
        visible: root.hasSnapshot && root.primaryModelText.length > 0
        text: visible
            ? Translation.translate("Primary model: %1", [root.primaryModelText], typeof i18n === "function" ? i18n : null, root.languagePreference)
            : ""
        font.weight: Font.DemiBold
        font.pointSize: Kirigami.Theme.smallFont.pointSize
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
        Layout.minimumWidth: 0
    }

    PlasmaComponents.Label {
        id: costLocalEstimateLabel
        objectName: "costLocalEstimateLabel"
        visible: root.hasSnapshot && root.snapshot.source === "local"
        text: visible
            ? Translation.translate("Local token-cost estimate", [], typeof i18n === "function" ? i18n : null, root.languagePreference)
            : ""
        color: Kirigami.Theme.disabledTextColor
        font.pointSize: Kirigami.Theme.smallFont.pointSize
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
        Layout.minimumWidth: 0
    }
}
