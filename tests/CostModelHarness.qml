import QtQuick
import "../contents/code/CostModel.mjs" as CostModel

Item {
    property bool assertionFailed: false

    function assert(condition, message) {
        if (!condition) {
            console.error("CostModelHarness failure: " + message)
            assertionFailed = true
            Qt.exit(1)
            throw new Error(message)
        }
    }

    function finish() { Qt.exit(assertionFailed ? 1 : 0) }

    Component.onCompleted: {
        var validPayload = [{
            provider: "codex",
            source: "local",
            sessionCostUSD: 0,
            sessionTokens: 0,
            last30DaysCostUSD: 10.455212920000001,
            last30DaysTokens: 139810857
        }]

        var normalized = CostModel.normalize(validPayload, "codex")
        assert(normalized !== null, "matching payload must normalize")
        assert(normalized.provider === "codex", "provider must be preserved")
        assert(normalized.source === "local", "source must be preserved")
        assert(normalized.sessionCostUSD === 0, "sessionCostUSD must be preserved")
        assert(normalized.sessionTokens === 0, "sessionTokens must be preserved")
        assert(normalized.last30DaysCostUSD === 10.455212920000001, "last30DaysCostUSD must be preserved")
        assert(normalized.last30DaysTokens === 139810857, "last30DaysTokens must be preserved")

        assert(Array.isArray(normalized.daily) && normalized.daily.length === 0, "omitted daily must default to an empty array")
        assert(normalized.primaryModel === "", "omitted daily must have no primary model")
        for (var optional of [null, {}, "invalid"]) {
            validPayload[0].daily = optional
            normalized = CostModel.normalize(validPayload, "codex")
            assert(normalized !== null && Array.isArray(normalized.daily) && normalized.daily.length === 0
                   && normalized.primaryModel === "", "invalid optional daily must be harmless")
        }

        validPayload[0].projects = [{ path: "/private/project" }]
        validPayload[0].daily = [
            { date: "2026-08-14", totalCost: 3.0041794, totalTokens: 16179755,
              modelBreakdowns: [{ modelName: "terra", cost: 2.7, totalTokens: 10 }, { modelName: "luna", cost: 0.3, totalTokens: 100 }] },
            { date: "2026-07-30", totalCost: 0, modelBreakdowns: [{ modelName: "sol", cost: 0 }] },
            { date: "2026-08-13", totalCost: 7.451, totalTokens: 123631102,
              modelBreakdowns: [{ modelName: "luna", cost: 4.2, totalTokens: 100 }, { modelName: "terra", cost: 3.2, totalTokens: 10 }] },
            null, {}, { date: "bad", totalCost: 1 }, { date: "2026-08-01", totalCost: -1 },
            { date: "2026-08-02", totalCost: NaN }, { date: "2026-08-03", totalCost: 1, totalTokens: -1 },
            { date: "2026-08-04", totalCost: 1, totalTokens: NaN }
        ]
        normalized = CostModel.normalize(validPayload, "codex")
        assert(normalized.daily.length === 3, "malformed days must be skipped")
        assert(normalized.daily[0].date === "2026-07-30" && normalized.daily[0].totalTokens === 0
               && normalized.daily[1].date === "2026-08-13" && normalized.daily[2].date === "2026-08-14", "daily must sort and default missing tokens")
        assert(Object.keys(normalized.daily[0]).length === 3 && !("modelBreakdowns" in normalized.daily[1]), "daily must expose only normalized fields")
        assert(normalized.primaryModel === "terra", "primary model must use cumulative cost")
        assert(!("projects" in normalized), "projects must never be exposed")

        validPayload[0].daily = [{ date: "2026-01-01", totalCost: 0, modelBreakdowns: [
            { modelName: "a", cost: 2, totalTokens: 1 }, { modelName: "b", cost: 2, totalTokens: 5 },
            { modelName: "bad", cost: -1, totalTokens: 999 }, { modelName: "bad", cost: NaN },
            { modelName: "bad", cost: 100, totalTokens: -1 }, { modelName: "", cost: 100 }
        ] }]
        assert(CostModel.normalize(validPayload, "codex").primaryModel === "b", "equal costs must break ties by tokens and ignore malformed breakdowns")
        validPayload[0].daily = []
        for (var day = 35; day >= 1; --day) {
            var date = day <= 31 ? "2026-01-" + (day < 10 ? "0" : "") + day : "2026-02-0" + (day - 31)
            validPayload[0].daily.push({ date: date, totalCost: day, totalTokens: day })
        }
        normalized = CostModel.normalize(validPayload, "codex")
        assert(normalized.daily.length === 30 && normalized.daily[0].date === "2026-01-06"
               && normalized.daily[29].date === "2026-02-04", "daily must retain the latest 30 entries in chronological order")

        // Empty payloads must hide the section rather than render placeholder data.
        assert(CostModel.normalize([], "codex") === null, "empty array payload must be hidden")
        assert(CostModel.normalize({}, "codex") === null, "empty object payload must be hidden")
        assert(CostModel.normalize(null, "codex") === null, "null payload must be hidden")
        assert(CostModel.normalize(undefined, "codex") === null, "undefined payload must be hidden")

        // Partial payloads (a required numeric field missing) must hide entirely.
        var partialPayload = [{
            provider: "codex",
            source: "local",
            sessionCostUSD: 0,
            sessionTokens: 0,
            last30DaysTokens: 139810857
            // last30DaysCostUSD intentionally omitted
        }]
        assert(CostModel.normalize(partialPayload, "codex") === null, "payload missing a required field must be hidden")

        // Non-finite numeric fields (Infinity/NaN) must hide entirely.
        var nonFinitePayload = [{
            provider: "codex",
            source: "local",
            sessionCostUSD: Infinity,
            sessionTokens: 0,
            last30DaysCostUSD: 10,
            last30DaysTokens: 139810857
        }]
        assert(CostModel.normalize(nonFinitePayload, "codex") === null, "Infinity field must be hidden")

        var nanPayload = [{
            provider: "codex",
            source: "local",
            sessionCostUSD: 0,
            sessionTokens: NaN,
            last30DaysCostUSD: 10,
            last30DaysTokens: 139810857
        }]
        assert(CostModel.normalize(nanPayload, "codex") === null, "NaN field must be hidden")

        // A payload for a different provider than requested must never be published.
        var wrongProviderPayload = [{
            provider: "claude",
            source: "local",
            sessionCostUSD: 1,
            sessionTokens: 1,
            last30DaysCostUSD: 1,
            last30DaysTokens: 1
        }]
        assert(CostModel.normalize(wrongProviderPayload, "codex") === null, "mismatched provider must be hidden")

        // Unsupported/failed cost results carry an error shape and must be hidden,
        // matching the existing usage-error convention.
        var unsupportedPayload = [{
            provider: "codex",
            error: { kind: "provider", code: 1, message: "cost scan unsupported" }
        }]
        assert(CostModel.normalize(unsupportedPayload, "codex") === null, "error-shaped payload must be hidden")

        // A payload with some valid nonzero fields and one invalid field must be
        // hidden entirely -- never a partial render mixing good and bad data.
        var mixedPayload = [{
            provider: "codex",
            source: "local",
            sessionCostUSD: 5,
            sessionTokens: 12345,
            last30DaysCostUSD: -1,
            last30DaysTokens: 139810857
        }]
        assert(CostModel.normalize(mixedPayload, "codex") === null, "nonzero payload with one invalid field must be hidden, not partially rendered")

        // Antigravity cost payloads omit totalCost/cost on unpriced experimental models/days
        var antigravityPayload = [{
            provider: "antigravity",
            source: "local",
            sessionCostUSD: 19.37,
            sessionTokens: 140076422,
            last30DaysCostUSD: 32.45,
            last30DaysTokens: 264063215,
            daily: [
                {
                    date: "2026-11-07",
                    totalTokens: 149968,
                    modelBreakdowns: [{ modelName: "gemini-3.8-flash-n", totalTokens: 149968 }]
                }
            ]
        }]
        var agNormalized = CostModel.normalize(antigravityPayload, "antigravity")
        assert(agNormalized !== null && agNormalized.daily.length === 1
               && agNormalized.daily[0].totalCost === 0
               && agNormalized.daily[0].totalTokens === 149968
               && agNormalized.primaryModel === "gemini-3.8-flash-n",
               "Antigravity daily/model entries without cost must default cost to 0 while keeping tokens and primaryModel")

        var remote = { provider: "codex", sessionTokens: 8, sessionCostStatus: "unknown",
                       last30DaysTokens: 12, last30DaysCostStatus: "partial", last30DaysCostUSD: 2,
                       daily: [{ date: "2026-11-04", totalTokens: 8, costStatus: "unknown",
                                 modelBreakdowns: [{ modelName: "a", totalTokens: 8, costStatus: "unknown" }] }] }
        var partial = CostModel.normalize(remote, "codex")
        assert(partial !== null && partial.sessionCostUSD === null && partial.sessionTokens === 8,
               "unknown prices must preserve tokens without inventing zero")
        assert(CostModel.formatPrice(partial.sessionCostUSD, partial.sessionCostStatus) === "—"
               && CostModel.formatPrice(partial.last30DaysCostUSD, partial.last30DaysCostStatus) === "≥ $2,00",
               "unknown and partial amounts must be distinct")
        assert(CostModel.formatDailyTooltip(partial.daily[0], false) === "Nov 4: — · 8 tokens",
               "unknown day price must remain unknown")
        assert(partial.models[0].modelName === "a" && partial.models[0].cost === null
               && partial.models[0].totalTokens === 8, "model breakdown must preserve unpriced tokens")
        remote.sessionCostUSD = 1
        assert(CostModel.normalize(remote, "codex") === null, "contradictory status must fail closed")
        delete remote.sessionCostUSD
        remote.sessionCostStatus = "partial"
        assert(CostModel.normalize(remote, "codex") === null, "partial requires a known subtotal")
        var single = CostModel.summarizeSnapshots([{provider: "codex"}], function() { return partial })
        assert(single.sessionCostStatus === "unknown" && single.sessionCostUSD === null
               && single.last30DaysCostStatus === "partial", "independent aggregate periods")

        // Local-only missing model prices keep cost-first ranking; the breakdown stays honest
        var localMissing = [{ date: "2026-11-04", totalTokens: 110, modelBreakdowns: [
            { modelName: "priced", cost: 2, totalTokens: 10 }, { modelName: "unpriced", totalTokens: 100 }] }]
        assert(CostModel.extractPrimaryModel(localMissing) === "priced",
               "unmarked missing price must not switch ranking to tokens")
        localMissing[0].modelBreakdowns.reverse()
        assert(CostModel.extractPrimaryModel(localMissing) === "priced", "ranking must not depend on order")
        localMissing[0].modelBreakdowns[0].costStatus = "unknown"
        assert(CostModel.extractPrimaryModel(localMissing) === "unpriced",
               "explicit remote marker ranks by tokens")

        // Combined All-overview cost aggregation
        var visibleList = [
            { provider: "claude" },
            { provider: "antigravity" },
            { provider: "grok" },
            { provider: "claude" } // duplicate must be ignored
        ]
        var fakeStore = {
            claude: { sessionCostUSD: 0.50, sessionTokens: 1000, last30DaysCostUSD: 25.50, last30DaysTokens: 49000000 },
            antigravity: { sessionCostUSD: 1.96, sessionTokens: 14900000, last30DaysCostUSD: 36.23, last30DaysTokens: 300700000 }
        }
        var totalSummary = CostModel.summarizeSnapshots(visibleList, function(id) {
            return fakeStore[id] || null
        })
        assert(totalSummary !== null
               && totalSummary.count === 2
               && Math.abs(totalSummary.sessionCostUSD - 2.46) < 0.0001
               && totalSummary.sessionTokens === 14901000
               && Math.abs(totalSummary.last30DaysCostUSD - 61.73) < 0.0001
               && totalSummary.last30DaysTokens === 349700000,
               "summarizeSnapshots must sum distinct visible providers with valid cost snapshots")

        assert(CostModel.summarizeSnapshots([{ provider: "grok" }], function() { return null }) === null,
               "summarizeSnapshots must return null when no provider has a cost snapshot")

        assert(totalSummary.sessionCostStatus === undefined && totalSummary.last30DaysCostStatus === undefined,
               "providers without cost support must not mark the overview partial")
        var missingSupported = CostModel.summarizeSnapshots(visibleList.concat([{ provider: "codex" }]),
            function(id) { return fakeStore[id] || null })
        assert(missingSupported.sessionCostStatus === "partial" && missingSupported.last30DaysCostStatus === "partial",
               "missing supported provider makes overview incomplete")
        visibleList.push({ provider: "codex" })
        fakeStore.codex = partial
        var combined = CostModel.summarizeSnapshots(visibleList, function(id) { return fakeStore[id] })
        assert(combined.count === 3 && combined.sessionCostStatus === "partial"
               && combined.sessionTokens === 14901008 && combined.last30DaysTokens === 349700012
               && Math.abs(combined.last30DaysCostUSD - 63.73) < 0.0001, "include partial provider once")
        finish()
    }
}
