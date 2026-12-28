import { isSupportedProvider } from "./CostRequestPolicy.mjs"

export function isFiniteNonNegative(value) {
    return typeof value === "number" && isFinite(value) && value >= 0
}

export function rawValue(object, key) {
    return Object.prototype.hasOwnProperty.call(object, key) ? object[key] : null
}

export function singleEntry(payload) {
    if (payload instanceof Array) {
        return payload.length === 1 ? payload[0] : null
    }
    if (payload && typeof payload === "object") {
        return payload
    }
    return null
}

export function validPrice(value, status) {
    if (status === "unknown") return value === undefined || value === null
    return (status === undefined || status === "partial") && isFiniteNonNegative(value)
}

export function formatPrice(value, status) {
    if (status === "unknown" || !isFiniteNonNegative(value)) return "—"
    return (status === "partial" ? "≥ " : "") + "$" + formatUsd(value)
}

export function validDailyEntry(day) {
    return day && typeof day === "object" && !(day instanceof Array)
        && typeof day.date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(day.date)
        && (day.totalCost !== undefined || day.totalTokens !== undefined)
        && ((day.totalCost === undefined && day.costStatus === undefined) || validPrice(day.totalCost, day.costStatus))
        && (day.totalTokens === undefined || isFiniteNonNegative(day.totalTokens))
}

export function normalizeDaily(daily) {
    if (!(daily instanceof Array)) {
        return []
    }
    var result = []
    for (var i = 0; i < daily.length; ++i) {
        var day = daily[i]
        if (validDailyEntry(day)) {
            var row = { date: day.date, totalCost: day.totalCost === undefined ? 0 : day.totalCost,
                        totalTokens: day.totalTokens === undefined ? 0 : day.totalTokens }
            if (day.costStatus) {
                row.costStatus = day.costStatus
                if (day.costStatus === "unknown") row.totalCost = null
            }
            result.push(row)
        }
    }
    result.sort(function(a, b) { return a.date < b.date ? -1 : (a.date > b.date ? 1 : 0) })
    return result.slice(-30)
}

function modelTotals(daily) {
    if (!(daily instanceof Array)) {
        return []
    }
    var totals = Object.create(null)
    var names = []
    for (var i = 0; i < daily.length; ++i) {
        var day = daily[i]
        if (!validDailyEntry(day) || !(day.modelBreakdowns instanceof Array)) {
            continue
        }
        for (var j = 0; j < day.modelBreakdowns.length; ++j) {
            var model = day.modelBreakdowns[j]
            if (!model || typeof model.modelName !== "string" || model.modelName.length === 0
                || (model.cost === undefined && model.totalTokens === undefined)
                || (model.cost !== undefined && !isFiniteNonNegative(model.cost))
                || (model.totalTokens !== undefined && !isFiniteNonNegative(model.totalTokens))) {
                continue
            }
            var name = model.modelName
            if (!totals[name]) {
                totals[name] = { modelName: name, cost: null, totalTokens: 0 }
                names.push(name)
            }
            var summary = totals[name]
            if (model.costStatus) summary.markedIncomplete = true
            if (model.cost !== undefined) summary.cost = (summary.cost || 0) + model.cost
            if (summary.costStatus || model.costStatus || model.cost === undefined)
                summary.costStatus = summary.cost === null ? "unknown" : "partial"
            summary.totalTokens += model.totalTokens === undefined ? 0 : model.totalTokens
        }
    }
    return names.map(function(name) { return totals[name] })
}

function primaryModel(models) {
    var best = null
    // Only explicit (remote) markers switch to tokens; an unmarked missing
    // local price keeps cost-first ranking.
    var byTokens = models.some(function(model) { return !!model.markedIncomplete })
    for (var i = 0; i < models.length; ++i) {
        var candidate = models[i]
        if (!best || (!byTokens && (candidate.cost || 0) > (best.cost || 0))
            || ((byTokens || (candidate.cost || 0) === (best.cost || 0)) && candidate.totalTokens > best.totalTokens)) {
            best = candidate
        }
    }
    return best ? best.modelName : ""
}

export function extractPrimaryModel(daily) {
    return primaryModel(modelTotals(daily))
}

// Normalizes exactly one `cost --provider {provider} --format json --json-only`
// response for the given expected provider. Returns a copied, validated
// snapshot on success, or null when the payload is empty, malformed,
// unsupported (error-shaped), for a different provider, or carries any
// non-finite/negative numeric field. Only explicit unknown prices may be absent.
export function normalize(payload, expectedProvider) {
    if (typeof expectedProvider !== "string" || expectedProvider.length === 0) {
        return null
    }

    var entry = singleEntry(payload)
    if (!entry || typeof entry !== "object" || entry instanceof Array) {
        return null
    }
    if (entry.error !== undefined && entry.error !== null) {
        return null
    }
    if (entry.provider !== expectedProvider) {
        return null
    }

    var sessionCostUSD = rawValue(entry, "sessionCostUSD")
    var sessionTokens = rawValue(entry, "sessionTokens")
    var last30DaysCostUSD = rawValue(entry, "last30DaysCostUSD")
    var last30DaysTokens = rawValue(entry, "last30DaysTokens")

    if (!validPrice(entry.sessionCostUSD, entry.sessionCostStatus)
        || !isFiniteNonNegative(sessionTokens)
        || !validPrice(entry.last30DaysCostUSD, entry.last30DaysCostStatus)
        || !isFiniteNonNegative(last30DaysTokens)) {
        return null
    }

    var models = modelTotals(entry.daily)
    return {
        provider: entry.provider,
        sessionCostStatus: entry.sessionCostStatus,
        last30DaysCostStatus: entry.last30DaysCostStatus,
        source: rawValue(entry, "source"),
        sessionCostUSD: sessionCostUSD,
        sessionTokens: sessionTokens,
        last30DaysCostUSD: last30DaysCostUSD,
        last30DaysTokens: last30DaysTokens,
        daily: normalizeDaily(entry.daily),
        models: models,
        primaryModel: primaryModel(models)
    }
}

var MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
var MONTHS_ES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]

// Comma-decimal / dot-thousands contract locked by ProviderRowHarness & goldens.
export function formatUsd(value) {
    var rounded = Math.round(value * 100) / 100
    var negative = rounded < 0
    var fixed = Math.abs(rounded).toFixed(2)
    var parts = fixed.split(".")
    var grouped = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ".")
    return (negative ? "-" : "") + grouped + "," + parts[1]
}

export function formatTokensAbbreviated(value) {
    var rounded = Math.round(value)
    var negative = rounded < 0
    var absValue = Math.abs(rounded)

    var suffix = ""
    var divisor = 1
    if (absValue >= 1000000000) {
        suffix = "B"
        divisor = 1000000000
    } else if (absValue >= 1000000) {
        suffix = "M"
        divisor = 1000000
    } else if (absValue >= 1000) {
        suffix = "K"
        divisor = 1000
    }

    if (suffix === "") {
        return (negative ? "-" : "") + String(absValue)
    }

    var fixed = (absValue / divisor).toFixed(1)
    var parts = fixed.split(".")
    return (negative ? "-" : "") + parts[0] + "," + parts[1] + suffix
}

export function formatDailyDate(isoDate, isSpanish) {
    if (typeof isoDate !== "string") {
        return ""
    }
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate)
    if (!match) {
        return isoDate
    }
    var monthIndex = parseInt(match[2], 10) - 1
    var dayNum = parseInt(match[3], 10)
    var months = isSpanish ? MONTHS_ES : MONTHS_EN
    var monthName = months[monthIndex]
    if (!monthName) {
        return isoDate
    }
    return isSpanish ? (dayNum + " " + monthName) : (monthName + " " + dayNum)
}

export function formatDailyTooltip(entry, isSpanish) {
    if (!entry || typeof entry !== "object") {
        return ""
    }
    var dateLabel = formatDailyDate(entry.date, isSpanish)
    if (dateLabel.length === 0) {
        return ""
    }
    var hasCost = isFiniteNonNegative(entry.totalCost) && entry.totalCost > 0
    var hasTokens = isFiniteNonNegative(entry.totalTokens) && entry.totalTokens > 0
    if (entry.costStatus) {
        return dateLabel + ": " + formatPrice(entry.totalCost, entry.costStatus)
            + (hasTokens ? " · " + formatTokensAbbreviated(entry.totalTokens) + " tokens" : "")
    }
    if (hasCost && hasTokens) {
        return dateLabel + ": $" + formatUsd(entry.totalCost) + " · " + formatTokensAbbreviated(entry.totalTokens) + " tokens"
    }
    if (hasCost) {
        return dateLabel + ": $" + formatUsd(entry.totalCost)
    }
    if (hasTokens) {
        return dateLabel + ": " + formatTokensAbbreviated(entry.totalTokens) + " tokens"
    }
    return dateLabel + ": $0,00"
}

export function summarizeSnapshots(visibleProviders, snapshotLookup) {
    if (!Array.isArray(visibleProviders) || typeof snapshotLookup !== "function") {
        return null
    }
    var seen = Object.create(null)
    var count = 0
    var result = { sessionTokens: 0, last30DaysTokens: 0, sessionCostUSD: null, last30DaysCostUSD: null }
    var missing = false

    for (var i = 0; i < visibleProviders.length; ++i) {
        var entry = visibleProviders[i]
        var provider = entry && typeof entry.provider === "string" ? entry.provider : ""
        if (!isSupportedProvider(provider) || seen[provider]) {
            continue
        }
        seen[provider] = true
        var snap = snapshotLookup(provider)
        if (!snap || typeof snap !== "object"
            || !validPrice(snap.sessionCostUSD, snap.sessionCostStatus)
            || !isFiniteNonNegative(snap.sessionTokens)
            || !validPrice(snap.last30DaysCostUSD, snap.last30DaysCostStatus)
            || !isFiniteNonNegative(snap.last30DaysTokens)) {
            missing = true
            continue
        }
        count += 1
        addPeriod(result, snap, "session")
        addPeriod(result, snap, "last30Days")
    }
    if (count === 0) return null
    result.count = count
    for (var period of ["session", "last30Days"]) {
        if (result[period + "CostUSD"] === null) result[period + "CostStatus"] = "unknown"
        else if (missing) result[period + "CostStatus"] = "partial"
    }
    return result
}

function addPeriod(result, snap, period) {
    var price = period + "CostUSD"
    var status = period + "CostStatus"
    result[period + "Tokens"] += snap[period + "Tokens"]
    if (isFiniteNonNegative(snap[price])) result[price] = (result[price] || 0) + snap[price]
    if (snap[status]) result[status] = "partial"
}
