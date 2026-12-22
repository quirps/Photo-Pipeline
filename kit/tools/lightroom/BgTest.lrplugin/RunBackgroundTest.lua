local LrApplication = import 'LrApplication'
local LrApplicationView = import 'LrApplicationView'
local LrDevelopController = import 'LrDevelopController'
local LrDialogs = import 'LrDialogs'
local LrExportSession = import 'LrExportSession'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'

local LrDate = nil
pcall(function()
    LrDate = import 'LrDate'
end)

local PLUGIN_DIR = _PLUGIN.path
local PARENT_DIR = LrPathUtils.parent(PLUGIN_DIR)
local OUT_DIR = LrPathUtils.child(PARENT_DIR, "out")
local ORIG_DIR = LrPathUtils.child(OUT_DIR, "orig")
local MASK_DIR = LrPathUtils.child(OUT_DIR, "mask")
local TMP_ROOT = LrPathUtils.child(OUT_DIR, "tmp")
local TELEMETRY_DIR = LrPathUtils.child(OUT_DIR, "telemetry")
local TELEMETRY_INDEX = LrPathUtils.child(OUT_DIR, "telemetry.jsonl")
local STATUS_PATH = LrPathUtils.child(OUT_DIR, "status.txt")
local LOG_PATH = LrPathUtils.child(LrPathUtils.child(OUT_DIR, "logs"), "batch.log")
local STATE_PATH = LrPathUtils.child(OUT_DIR, "state.tsv")
local BACKGROUND_FLAG = LrPathUtils.child(PARENT_DIR, "background.flag")
local STOP_FLAG = LrPathUtils.child(PARENT_DIR, "stop.flag")

local MASK_SUBTYPE = "background"

local BLACK_GLOBALS = {
    Exposure2012   = -5,
    Contrast2012   = -100,
    Highlights2012 = -100,
    Shadows2012    = -100,
    Whites2012     = -100,
    Blacks2012     = -100,
    Clarity2012    = -100,
    Vibrance       = -100,
    Saturation     = -100,
    Dehaze         = -100,
    Texture        = -100,
}

local WHITE_LOCAL_PARAMS = {
    { "local_Exposure",   4 },
    { "local_Contrast",   100 },
    { "local_Highlights", 100 },
    { "local_Shadows",    100 },
    { "local_Whites",     100 },
    { "local_Blacks",     100 },
    { "local_Clarity",    100 },
}

LrFileUtils.createAllDirectories(ORIG_DIR)
LrFileUtils.createAllDirectories(MASK_DIR)
LrFileUtils.createAllDirectories(TMP_ROOT)
LrFileUtils.createAllDirectories(TELEMETRY_DIR)
LrFileUtils.createAllDirectories(LrPathUtils.parent(LOG_PATH))

local function log(msg)
    local f = io.open(LOG_PATH, "a")
    if f then
        f:write(string.format("[%s] %s\n", os.date("%Y-%m-%d %H:%M:%S"), tostring(msg)))
        f:close()
    end
end

local function setStatus(text)
    local f = io.open(STATUS_PATH, "w")
    if f then
        f:write(string.format("[%s] %s\n", os.date("%Y-%m-%d %H:%M:%S"), tostring(text)))
        f:close()
    end
end

local function isBackground()
    return LrFileUtils.exists(BACKGROUND_FLAG)
end

local function nowMs()
    if LrDate and LrDate.currentTime then
        local ok, t = pcall(LrDate.currentTime)
        if ok and type(t) == "number" then
            if t > 1e14 then
                return t / 1000.0
            elseif t > 1e11 then
                return t
            else
                return t * 1000.0
            end
        end
    end
    return os.time() * 1000.0
end

local function roundNum(x, digits)
    local m = 10 ^ (digits or 3)
    return math.floor(x * m + 0.5) / m
end

local function jsonEscape(s)
    s = tostring(s)
    s = s:gsub("\\", "\\\\")
    s = s:gsub('"', '\\"')
    s = s:gsub("\n", "\\n")
    s = s:gsub("\r", "\\r")
    s = s:gsub("\t", "\\t")
    s = s:gsub("[%z\1-\31]", function(c)
        return string.format("\\u%04x", string.byte(c))
    end)
    return '"' .. s .. '"'
end

local function isArray(t)
    local count, maxIndex = 0, 0
    for k in pairs(t) do
        if type(k) ~= "number" then
            return false
        end
        count = count + 1
        if k > maxIndex then
            maxIndex = k
        end
    end
    return count > 0 and count == maxIndex
end

local function toJSON(value, depth)
    depth = depth or 0
    local tv = type(value)
    if value == nil then
        return "null"
    elseif tv == "string" then
        return jsonEscape(value)
    elseif tv == "number" then
        if value ~= value or value == math.huge or value == -math.huge then
            return "null"
        end
        return tostring(value)
    elseif tv == "boolean" then
        return value and "true" or "false"
    elseif tv == "table" then
        if depth > 12 then
            return '"[max depth]"'
        end
        local parts = {}
        if isArray(value) then
            for i = 1, #value do
                parts[#parts + 1] = toJSON(value[i], depth + 1)
            end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        for k, v in pairs(value) do
            local tk = type(k)
            if tk == "string" or tk == "number" then
                parts[#parts + 1] = jsonEscape(tostring(k)) .. ":" .. toJSON(v, depth + 1)
            end
        end
        return "{" .. table.concat(parts, ",") .. "}"
    else
        return jsonEscape(tostring(value))
    end
end

local function writeJson(path, value)
    local ok, text = pcall(function()
        return toJSON(value, 0)
    end)
    if not ok then
        text = '"' .. jsonEscape("serialize error: " .. tostring(text)) .. '"'
    end
    local f = io.open(path, "w")
    if f then
        f:write(text)
        f:close()
        return true
    end
    return false
end

local function dumpJson(telDir, name, value)
    if not telDir then
        return false
    end
    return writeJson(LrPathUtils.child(telDir, name), value)
end

local function readTextFile(path)
    local f = io.open(path, "r")
    if not f then
        return nil
    end
    local data = f:read("*a")
    f:close()
    return data
end

local function decodeJson(text)
    local pos = 1
    local len = #text
    local parseValue

    local function skipWs()
        while pos <= len do
            local c = text:sub(pos, pos)
            if c == " " or c == "\n" or c == "\r" or c == "\t" then
                pos = pos + 1
            else
                break
            end
        end
    end

    local function parseString()
        pos = pos + 1
        local out = {}
        while true do
            if pos > len then
                error("unterminated string")
            end
            local c = text:sub(pos, pos)
            if c == '"' then
                pos = pos + 1
                break
            elseif c == "\\" then
                local n = text:sub(pos + 1, pos + 1)
                pos = pos + 2
                if n == '"' or n == "\\" or n == "/" then
                    out[#out + 1] = n
                elseif n == "b" then
                    out[#out + 1] = "\b"
                elseif n == "f" then
                    out[#out + 1] = "\f"
                elseif n == "n" then
                    out[#out + 1] = "\n"
                elseif n == "r" then
                    out[#out + 1] = "\r"
                elseif n == "t" then
                    out[#out + 1] = "\t"
                elseif n == "u" then
                    local code = tonumber(text:sub(pos, pos + 3), 16)
                    pos = pos + 4
                    if code then
                        if code >= 0xD800 and code <= 0xDBFF and text:sub(pos, pos + 1) == "\\u" then
                            local lo = tonumber(text:sub(pos + 2, pos + 5), 16)
                            pos = pos + 6
                            if lo then
                                code = 0x10000 + (code - 0xD800) * 1024 + (lo - 0xDC00)
                            end
                        end
                        if code < 0x80 then
                            out[#out + 1] = string.char(code)
                        elseif code < 0x800 then
                            out[#out + 1] = string.char(0xC0 + math.floor(code / 0x40), 0x80 + code % 0x40)
                        elseif code < 0x10000 then
                            out[#out + 1] = string.char(0xE0 + math.floor(code / 0x1000), 0x80 + math.floor(code / 0x40) % 0x40, 0x80 + code % 0x40)
                        else
                            out[#out + 1] = string.char(0xF0 + math.floor(code / 0x40000), 0x80 + math.floor(code / 0x1000) % 0x40, 0x80 + math.floor(code / 0x40) % 0x40, 0x80 + code % 0x40)
                        end
                    end
                else
                    out[#out + 1] = n
                end
            else
                out[#out + 1] = c
                pos = pos + 1
            end
        end
        return table.concat(out)
    end

    local function parseNumber()
        local start = pos
        while pos <= len do
            local c = text:sub(pos, pos)
            if c:match("[%-%+%.eE0-9]") then
                pos = pos + 1
            else
                break
            end
        end
        return tonumber(text:sub(start, pos - 1))
    end

    local function parseArray()
        pos = pos + 1
        local arr = {}
        skipWs()
        if text:sub(pos, pos) == "]" then
            pos = pos + 1
            return arr
        end
        while true do
            skipWs()
            arr[#arr + 1] = parseValue()
            skipWs()
            local c = text:sub(pos, pos)
            if c == "," then
                pos = pos + 1
            elseif c == "]" then
                pos = pos + 1
                break
            else
                error("bad array at " .. tostring(pos))
            end
        end
        return arr
    end

    local function parseObject()
        pos = pos + 1
        local obj = {}
        skipWs()
        if text:sub(pos, pos) == "}" then
            pos = pos + 1
            return obj
        end
        while true do
            skipWs()
            local k = parseString()
            skipWs()
            if text:sub(pos, pos) ~= ":" then
                error("expected colon at " .. tostring(pos))
            end
            pos = pos + 1
            skipWs()
            local v = parseValue()
            if v ~= nil then
                obj[k] = v
            end
            skipWs()
            local c = text:sub(pos, pos)
            if c == "," then
                pos = pos + 1
            elseif c == "}" then
                pos = pos + 1
                break
            else
                error("bad object at " .. tostring(pos))
            end
        end
        return obj
    end

    parseValue = function()
        skipWs()
        local c = text:sub(pos, pos)
        if c == '"' then
            return parseString()
        elseif c == "{" then
            return parseObject()
        elseif c == "[" then
            return parseArray()
        elseif c == "t" then
            pos = pos + 4
            return true
        elseif c == "f" then
            pos = pos + 5
            return false
        elseif c == "n" then
            pos = pos + 4
            return nil
        else
            return parseNumber()
        end
    end

    skipWs()
    return parseValue()
end

local function readJsonFile(path)
    local raw = readTextFile(path)
    if not raw then
        return nil, "missing"
    end
    local ok, value = pcall(decodeJson, raw)
    if not ok then
        return nil, tostring(value)
    end
    return value
end

local function safeMasks()
    local ok, res = pcall(function()
        return LrDevelopController.getAllMasks()
    end)
    if ok and type(res) == "table" then
        return res
    end
    return {}
end

local function getStem(photo)
    local name = photo:getFormattedMetadata("fileName") or "unknown"
    return LrPathUtils.removeExtension(name)
end

local function findOutputFile(dir, stem)
    for _, ext in ipairs({ ".png", ".jpg" }) do
        local candidate = LrPathUtils.child(dir, stem .. ext)
        if LrFileUtils.exists(candidate) then
            return candidate
        end
    end
    return nil
end

local function loadState()
    local state = {}
    if not LrFileUtils.exists(STATE_PATH) then
        return state
    end
    local f = io.open(STATE_PATH, "r")
    if not f then
        return state
    end
    for line in f:lines() do
        local stem, status, detail = line:match("^([^\t]*)\t([^\t]*)\t?(.*)$")
        if stem and stem ~= "" and status and status ~= "" then
            state[stem] = { status = status, detail = detail or "" }
        end
    end
    f:close()
    return state
end

local function saveState(state)
    local stems = {}
    for stem in pairs(state) do
        stems[#stems + 1] = stem
    end
    table.sort(stems)
    local f = io.open(STATE_PATH, "w")
    if not f then
        log("WARNING: could not write state file " .. STATE_PATH)
        return
    end
    for _, stem in ipairs(stems) do
        local st = state[stem]
        local detail = tostring(st.detail or ""):gsub("[\r\n\t]", " ")
        f:write(stem .. "\t" .. st.status .. "\t" .. detail .. "\n")
    end
    f:close()
end

local function isAlreadyDone(stem, state)
    local origExists = findOutputFile(ORIG_DIR, stem) ~= nil
    local maskExists = findOutputFile(MASK_DIR, stem) ~= nil
    local st = state[stem]
    if st and st.status == "ok" and origExists and maskExists then
        return true
    end
    if st and st.status == "skipped" and origExists then
        return true
    end
    if not st and origExists and maskExists then
        state[stem] = { status = "ok", detail = "adopted existing outputs" }
        return true
    end
    return false
end

local function renderSettings(dir, format)
    local s = {
        LR_export_destinationType       = "specificFolder",
        LR_export_destinationPathPrefix = dir,
        LR_export_useSubfolder          = false,
        am_internalRender              = true,
        LR_collisionHandling            = "rename",
        LR_format                       = format,
        LR_outputSharpeningOn           = false,
        LR_export_colorSpace            = "sRGB",
        LR_size_doConstrain             = false,
    }
    if format == "JPEG" then
        s.LR_jpeg_quality = 1.0
    end
    return s
end

local function exportRender(photo, settings)
    local renderedPath = nil
    local ok, err = LrTasks.pcall(function()
        local session = LrExportSession({
            photosToExport = { photo },
            exportSettings = settings,
        })
        session:doExportOnCurrentTask()
        for _, rendition in session:renditions() do
            local okRender, path = rendition:waitForRender()
            if okRender then
                renderedPath = path
            end
        end
    end)
    if not ok then
        log("exportRender error: " .. tostring(err))
    end
    return renderedPath
end

local function publishFile(src, dst)
    if not src or not LrFileUtils.exists(src) then
        return false
    end
    if LrFileUtils.exists(dst) then
        LrFileUtils.delete(dst)
    end
    local dir = LrPathUtils.parent(dst)
    if dir and not LrFileUtils.exists(dir) then
        LrFileUtils.createAllDirectories(dir)
    end
    local ok, moved = LrTasks.pcall(LrFileUtils.move, src, dst)
    return ok and moved and LrFileUtils.exists(dst)
end

local function exportToOutput(photo, stem, kind, outDir, suffixTag)
    local tmp = LrPathUtils.child(TMP_ROOT, stem .. "_" .. suffixTag .. "_" .. os.time() .. "_" .. math.random(100000))
    LrFileUtils.createAllDirectories(tmp)
    local fmt = "PNG"
    local src = exportRender(photo, renderSettings(tmp, "PNG"))
    if not src then
        log(stem .. ": PNG " .. kind .. " render failed; retrying JPEG")
        LrFileUtils.delete(tmp)
        LrFileUtils.createAllDirectories(tmp)
        fmt = "JPEG"
        src = exportRender(photo, renderSettings(tmp, "JPEG"))
    end
    if not src then
        LrFileUtils.delete(tmp)
        return nil, kind .. " render failed"
    end
    local ext = fmt == "PNG" and ".png" or ".jpg"
    local dst = LrPathUtils.child(outDir, stem .. ext)
    local published = publishFile(src, dst)
    LrFileUtils.delete(tmp)
    if not published then
        return nil, "could not move " .. kind .. " render"
    end
    log(stem .. ": " .. kind .. " -> " .. dst)
    return dst
end

local function recoverInterruptedAttempt(photo, catalog, stem, telDir)
    local finalPath = LrPathUtils.child(telDir, "telemetry.json")
    local beforeSettingsPath = LrPathUtils.child(telDir, "settings_before.json")
    if LrFileUtils.exists(finalPath) or not LrFileUtils.exists(beforeSettingsPath) then
        return false
    end

    log(stem .. ": previous attempt was interrupted; recovering catalog state")
    local saved, parseErr = readJsonFile(beforeSettingsPath)
    if not saved then
        log(stem .. ": recovery could not parse settings_before.json: " .. tostring(parseErr))
    end

    local masksText = readTextFile(LrPathUtils.child(telDir, "masks_before.json"))
    local haveMaskBaseline = masksText ~= nil
    local beforeIds = {}
    if masksText then
        for id in masksText:gmatch('"ID"%s*:%s*"([^"]+)"') do
            beforeIds[id] = true
        end
    end

    local ok, err = LrTasks.pcall(function()
        LrTasks.pcall(LrDevelopController.stopTracking)
        if LrApplicationView.getCurrentModuleName() ~= "develop" then
            LrApplicationView.switchToModule("develop")
            LrTasks.sleep(1.5)
        end
        LrDevelopController.goToMasking()
        LrTasks.sleep(0.5)

        local removed = 0
        if haveMaskBaseline then
            for _, m in ipairs(safeMasks()) do
                if not beforeIds[m.ID] then
                    local okDel = pcall(function()
                        LrDevelopController.deleteMask(m.ID)
                    end)
                    LrTasks.sleep(0.3)
                    removed = removed + 1
                    log(stem .. ": recovery deleted temp mask " .. tostring(m.ID) .. " ok=" .. tostring(okDel))
                end
            end
        end

        if saved then
            local status = catalog:withWriteAccessDo("BG Test recovery restore", function()
                photo:applyDevelopSettings(saved, "BG Test Recovery")
            end, { timeout = 30 })
            if status ~= "executed" then
                error("recovery restore catalog busy status=" .. tostring(status))
            end
            log(stem .. ": recovery restored develop settings (removed masks=" .. removed .. ")")
            LrTasks.sleep(0.4)
        end
    end)
    if not ok then
        log(stem .. ": recovery ERROR: " .. tostring(err))
        return false
    end
    return true
end

local function processPhoto(photo, catalog)
    local stem = getStem(photo)
    local telDir = LrPathUtils.child(TELEMETRY_DIR, stem)
    LrFileUtils.createAllDirectories(telDir)
    local timings = {}
    local tStart = nowMs()
    local tel = {
        stem = stem,
        subtype = MASK_SUBTYPE,
        source_path = photo:getRawMetadata("path"),
        started_at = os.date("%Y-%m-%dT%H:%M:%S"),
        timings_ms = timings,
    }
    local finalized = false
    local function finalize(status, detail, extra)
        if finalized then
            return
        end
        finalized = true
        timings.total = roundNum(nowMs() - tStart, 1)
        tel.status = status
        tel.detail = detail
        tel.ended_at = os.date("%Y-%m-%dT%H:%M:%S")
        if extra then
            for k, v in pairs(extra) do
                tel[k] = v
            end
        end
        writeJson(LrPathUtils.child(telDir, "telemetry.json"), tel)
        local f = io.open(TELEMETRY_INDEX, "a")
        if f then
            f:write(toJSON(tel, 0) .. "\n")
            f:close()
        end
    end

    log("=== " .. stem .. " ===")
    local t = nowMs()
    catalog:setActiveSources({ catalog.kAllPhotos })
    LrTasks.sleep(0.4)
    catalog:setSelectedPhotos(photo, { photo })
    LrTasks.sleep(1.2)
    if catalog:getTargetPhoto() ~= photo then
        LrTasks.sleep(1.0)
    end
    timings.select = roundNum(nowMs() - t, 1)
    local targetOk = (catalog:getTargetPhoto() == photo)
    log(stem .. ": selected, target=" .. tostring(targetOk))
    tel.target_selected = targetOk

    t = nowMs()
    local recovered = recoverInterruptedAttempt(photo, catalog, stem, telDir)
    timings.recovery = roundNum(nowMs() - t, 1)
    if recovered then
        LrTasks.sleep(0.5)
    end

    t = nowMs()
    local cleanDst, cleanErr = exportToOutput(photo, stem, "clean", ORIG_DIR, "clean")
    timings.clean_export = roundNum(nowMs() - t, 1)
    if not cleanDst then
        log(stem .. ": ERROR " .. tostring(cleanErr))
        finalize("error", cleanErr)
        return "error", cleanErr
    end

    t = nowMs()
    local saved = photo:getDevelopSettings()
    timings.read_settings = roundNum(nowMs() - t, 1)
    if not saved then
        log(stem .. ": ERROR could not read develop settings")
        finalize("error", "could not read develop settings")
        return "error", "could not read develop settings"
    end
    dumpJson(telDir, "settings_before.json", saved)

    t = nowMs()
    LrTasks.pcall(function()
        catalog:withWriteAccessDo("BG Test snapshot", function()
            photo:createDevelopSnapshot("BG Test Before " .. stem, true)
        end, { timeout = 10 })
    end)
    timings.snapshot = roundNum(nowMs() - t, 1)

    local idsBefore = {}
    local maskID = nil
    local mutated = false

    local function cleanup()
        local tc = nowMs()
        LrTasks.pcall(LrDevelopController.stopTracking)

        if mutated then
            local tr = nowMs()
            local okRestore, restoreErr = LrTasks.pcall(function()
                local status = catalog:withWriteAccessDo("BG Test restore", function()
                    photo:applyDevelopSettings(saved, "BG Test Restore")
                end, { timeout = 30 })
                if status ~= "executed" then
                    error("catalog busy status=" .. tostring(status))
                end
            end)
            timings.restore = roundNum(nowMs() - tr, 1)
            if not okRestore then
                log(stem .. ": RESTORE FAILED: " .. tostring(restoreErr))
            else
                log(stem .. ": develop settings restored")
            end
            LrTasks.sleep(0.3)
            local okAfter, afterSettings = LrTasks.pcall(function()
                return photo:getDevelopSettings()
            end)
            if okAfter and afterSettings then
                dumpJson(telDir, "settings_after_restore.json", afterSettings)
            else
                log(stem .. ": settings_after_restore dump failed: " .. tostring(afterSettings))
            end
        end

        local td = nowMs()
        local toDelete = {}
        for _, m in ipairs(safeMasks()) do
            if not idsBefore[m.ID] then
                toDelete[#toDelete + 1] = m.ID
            end
        end
        for _, id in ipairs(toDelete) do
            local okDel = pcall(function()
                LrDevelopController.deleteMask(id)
            end)
            LrTasks.sleep(0.3)
            log(stem .. ": delete temp mask " .. tostring(id) .. " ok=" .. tostring(okDel))
        end
        timings.cleanup_masks = roundNum(nowMs() - td, 1)
        dumpJson(telDir, "masks_after_cleanup.json", safeMasks())
        timings.cleanup_total = roundNum(nowMs() - tc, 1)
    end

    local ok, a, b = LrTasks.pcall(function()
        local tm = nowMs()
        if LrApplicationView.getCurrentModuleName() ~= "develop" then
            LrApplicationView.switchToModule("develop")
            LrTasks.sleep(1.5)
        end
        timings.module_switch = roundNum(nowMs() - tm, 1)

        local tg = nowMs()
        LrDevelopController.goToMasking()
        LrTasks.sleep(0.5)
        timings.go_to_masking = roundNum(nowMs() - tg, 1)

        local tb = nowMs()
        local masksBefore = safeMasks()
        for _, m in ipairs(masksBefore) do
            idsBefore[m.ID] = true
        end
        dumpJson(telDir, "masks_before.json", masksBefore)
        timings.masks_before = roundNum(nowMs() - tb, 1)
        log(stem .. ": masks before = " .. #masksBefore)

        local tc = nowMs()
        LrDevelopController.createNewMask("aiSelection", MASK_SUBTYPE)
        timings.create_mask_call = roundNum(nowMs() - tc, 1)

        local tw = nowMs()
        local waitPolls = 0
        for poll = 1, 60 do
            waitPolls = poll
            LrTasks.sleep(0.25)
            for _, m in ipairs(safeMasks()) do
                if not idsBefore[m.ID] then
                    maskID = m.ID
                    break
                end
            end
            if maskID then
                break
            end
        end
        timings.mask_wait = roundNum(nowMs() - tw, 1)
        tel.mask_wait_polls = waitPolls

        if not maskID then
            return false, "no_mask"
        end
        log(stem .. ": AI mask created id=" .. tostring(maskID))
        tel.mask_id = tostring(maskID)

        local tmInfo = nowMs()
        local masksAfterCreate = safeMasks()
        dumpJson(telDir, "masks_after_create.json", masksAfterCreate)
        local okSel, selBefore = pcall(function()
            return LrDevelopController.getSelectedMask()
        end)
        tel.selected_mask_after_create = okSel and tostring(selBefore) or "error"
        local okSet, settingsWithMask = LrTasks.pcall(function()
            return photo:getDevelopSettings()
        end)
        if okSet and settingsWithMask then
            dumpJson(telDir, "settings_after_create.json", settingsWithMask)
        else
            log(stem .. ": settings_after_create dump failed: " .. tostring(settingsWithMask))
        end
        timings.mask_metadata_dumps = roundNum(nowMs() - tmInfo, 1)

        if LrDevelopController.getSelectedMask() ~= maskID then
            local tsm = nowMs()
            LrDevelopController.selectMask(maskID)
            LrTasks.sleep(0.5)
            timings.select_mask = roundNum(nowMs() - tsm, 1)
        end
        if LrDevelopController.getSelectedMask() ~= maskID then
            error("new AI mask is not selected")
        end

        local tglo = nowMs()
        mutated = true
        local status = catalog:withWriteAccessDo("BG Test matte globals", function()
            photo:applyDevelopSettings(BLACK_GLOBALS, "BG Test Matte Black")
        end, { timeout = 10 })
        if status ~= "executed" then
            error("catalog busy applying globals: " .. tostring(status))
        end
        LrTasks.sleep(0.5)
        timings.apply_globals = roundNum(nowMs() - tglo, 1)

        local tboost = nowMs()
        for _, entry in ipairs(WHITE_LOCAL_PARAMS) do
            local okSetP, setErr = LrTasks.pcall(function()
                if LrDevelopController.getSelectedMask() ~= maskID then
                    error("selected mask changed")
                end
                LrDevelopController.startTracking(entry[1])
                LrTasks.sleep(0.1)
                LrDevelopController.setValue(entry[1], entry[2])
                LrTasks.sleep(0.1)
            end)
            local stopped, stopErr = LrTasks.pcall(LrDevelopController.stopTracking)
            if not okSetP then
                error("setValue failed " .. entry[1] .. ": " .. tostring(setErr))
            end
            if not stopped then
                error("stopTracking failed: " .. tostring(stopErr))
            end
            LrTasks.sleep(0.15)
        end
        timings.boost = roundNum(nowMs() - tboost, 1)
        log(stem .. ": local mask boosted")

        local tp = nowMs()
        local okPeak, peakSettings = LrTasks.pcall(function()
            return photo:getDevelopSettings()
        end)
        if okPeak and peakSettings then
            dumpJson(telDir, "settings_peak.json", peakSettings)
        else
            log(stem .. ": settings_peak dump failed: " .. tostring(peakSettings))
        end
        dumpJson(telDir, "masks_peak.json", safeMasks())
        timings.peak_dumps = roundNum(nowMs() - tp, 1)

        local tmatte = nowMs()
        local matteDst, matteErr = exportToOutput(photo, stem, "mask", MASK_DIR, "mask")
        timings.matte_export = roundNum(nowMs() - tmatte, 1)
        if not matteDst then
            error(matteErr)
        end
        return true, "ok"
    end)

    cleanup()

    if not ok then
        log(stem .. ": ERROR " .. tostring(a))
        finalize("error", tostring(a))
        return "error", tostring(a)
    end
    if a == false then
        log(stem .. ": skipped (" .. tostring(b) .. ")")
        finalize("skipped", tostring(b))
        return "skipped", tostring(b)
    end
    finalize("ok", "ok")
    return "ok", "ok"
end

local function readPathsFile()
    local pathsFile = LrPathUtils.child(PARENT_DIR, "paths.txt")
    if not LrFileUtils.exists(pathsFile) then
        return nil
    end
    local paths = {}
    local f = io.open(pathsFile, "r")
    if not f then
        return nil
    end
    for line in f:lines() do
        local trimmed = line:match("^%s*(.-)%s*$")
        if trimmed ~= "" and not trimmed:match("^#") then
            paths[#paths + 1] = trimmed
        end
    end
    f:close()
    return paths
end

local function resolvePhotosFromPaths(catalog, paths)
    local photos = {}
    for _, path in ipairs(paths) do
        local photo = nil
        local okFind, found = LrTasks.pcall(function()
            return catalog:findPhotoByPath(path)
        end)
        if okFind then
            photo = found
        end
        if not photo then
            if not LrFileUtils.exists(path) then
                log("paths.txt: missing file " .. path)
            else
                local added = nil
                local status = catalog:withWriteAccessDo("BG Test import", function()
                    added = catalog:addPhoto(path)
                end, { timeout = 30 })
                if status ~= "executed" then
                    log("paths.txt: catalog busy importing " .. path .. " status=" .. tostring(status))
                end
                photo = added
                if photo then
                    log("paths.txt: added to catalog " .. path)
                else
                    log("paths.txt: could not add " .. path)
                end
            end
        end
        if photo then
            photos[#photos + 1] = photo
        end
    end
    return photos
end

local function runBatch()
    local background = isBackground()
    local catalog = LrApplication.activeCatalog()
    local photos = nil
    local sourceLabel = nil
    local paths = readPathsFile()
    if paths and #paths > 0 then
        photos = resolvePhotosFromPaths(catalog, paths)
        sourceLabel = "paths.txt (" .. #paths .. " listed)"
    else
        photos = catalog:getTargetPhotos()
        sourceLabel = "current selection"
    end
    if not photos or #photos == 0 then
        log("No photos to process")
        setStatus("idle: no photos to process")
        if not background then
            LrDialogs.message("BG Test", "No photos to process. Select photos or add paths to paths.txt.", "info")
        end
        return
    end

    local state = loadState()
    local todo = {}
    local alreadyDoneCount = 0
    for _, photo in ipairs(photos) do
        local stem = getStem(photo)
        if isAlreadyDone(stem, state) then
            alreadyDoneCount = alreadyDoneCount + 1
        else
            todo[#todo + 1] = photo
        end
    end
    saveState(state)

    if #todo == 0 then
        log(string.format("Nothing to do: %d photo(s) already done", alreadyDoneCount))
        setStatus(string.format("done: nothing to do (%d already done)", alreadyDoneCount))
        if not background then
            LrDialogs.message("BG Test",
                string.format("All %d photo(s) are already processed (resume skip).\n\nOutputs: %s",
                    alreadyDoneCount, OUT_DIR), "info")
        end
        return
    end

    if not background then
        local sampleNames = {}
        for i = 1, math.min(8, #todo) do
            sampleNames[#sampleNames + 1] = getStem(todo[i])
        end
        local more = #todo > 8 and ("\n... and " .. (#todo - 8) .. " more") or ""
        local resumeNote = alreadyDoneCount > 0
            and string.format("\nResume: %d already done will be skipped.\n", alreadyDoneCount) or ""
        local msg = string.format(
            "Run Lightroom AI background masks for %d photo(s) on THIS PC?\n\nSource: %s%s\n%s%s\n\nOutput folder:\n%s\n\n" ..
            "Source files are not modified. Lightroom develop settings are temporarily changed and then restored, " ..
            "and temporary masks are deleted. Press Run to start.",
            #todo, sourceLabel, resumeNote, table.concat(sampleNames, "\n"), more, OUT_DIR)
        local choice = LrDialogs.confirm("BG Test - confirm AI compute", msg, "Run", "Cancel")
        if choice ~= "ok" then
            return
        end
    else
        log("Background mode enabled (no dialogs)")
    end

    log(string.format("Batch start: %d to process, %d already done, subtype=%s, background=%s",
        #todo, alreadyDoneCount, MASK_SUBTYPE, tostring(background)))
    setStatus(string.format("running: 0/%d to process (%d already done)", #todo, alreadyDoneCount))

    local progress
    if background then
        local function noop() end
        progress = {
            isCanceled = function()
                return LrFileUtils.exists(STOP_FLAG)
            end,
            setCaption = noop,
            setPortionComplete = noop,
            done = noop,
        }
    else
        progress = LrProgressScope({ title = "BG Test: Lightroom AI background masks" })
    end

    local okCount, skippedCount, failCount = 0, 0, 0
    local stoppedEarly = false
    local failedNames = {}
    local skippedNames = {}

    for i, photo in ipairs(todo) do
        if progress:isCanceled() or LrFileUtils.exists(STOP_FLAG) then
            log("Batch stopped before photo " .. i)
            stoppedEarly = true
            break
        end
        local stem = getStem(photo)
        progress:setCaption(string.format("%d/%d: %s", i, #todo, stem))
        progress:setPortionComplete(i - 1, #todo)
        setStatus(string.format("running: %d/%d %s", i, #todo, stem))

        local status, detail = processPhoto(photo, catalog)
        if status == "ok" then
            okCount = okCount + 1
            state[stem] = { status = "ok", detail = "ok" }
        elseif status == "skipped" then
            skippedCount = skippedCount + 1
            skippedNames[#skippedNames + 1] = stem
            state[stem] = { status = "skipped", detail = tostring(detail) }
        else
            failCount = failCount + 1
            failedNames[#failedNames + 1] = stem .. " (" .. tostring(detail) .. ")"
            state[stem] = { status = "error", detail = tostring(detail) }
        end
        saveState(state)
    end

    progress:setPortionComplete(#todo, #todo)
    progress:done()
    local doneMsg = string.format("Batch %s: ok=%d skipped=%d failed=%d (resume skipped %d)",
        stoppedEarly and "stopped" or "done", okCount, skippedCount, failCount, alreadyDoneCount)
    log(doneMsg)
    setStatus(doneMsg)

    if not background then
        local summary = string.format(
            "Done.\nThis run OK: %d\nThis run skipped (no mask): %d\nThis run failed: %d\nAlready done before: %d\n\nOutputs: %s\nState: %s\nLog: %s",
            okCount, skippedCount, failCount, alreadyDoneCount, OUT_DIR, STATE_PATH, LOG_PATH)
        if #skippedNames > 0 then
            summary = summary .. "\n\nSkipped:\n" .. table.concat(skippedNames, "\n")
        end
        if #failedNames > 0 then
            summary = summary .. "\n\nFailed:\n" .. table.concat(failedNames, "\n")
        end
        LrDialogs.message("BG Test complete", summary, "info")
    end
end

LrTasks.startAsyncTask(function()
    local background = isBackground()
    local ok, err = LrTasks.pcall(runBatch)
    if not ok then
        log("FATAL: " .. tostring(err))
        setStatus("error: " .. tostring(err))
        if not background then
            LrDialogs.message("BG Test failed", tostring(err), "critical")
        end
    end
end)
