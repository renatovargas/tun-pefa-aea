-- Keep codes such as 1.A.2.g.viii, 2.F.1.a or 25_alternative_allocation.py in their
-- left-to-right order inside Arabic (right-to-left) text. Without this, the bidirectional
-- algorithm moves the leading number to the end (1.A.2.g.viii is shown as A.2.g.viii.1).
-- Each code is wrapped in left-to-right marks (U+200E), which are invisible.
-- Used by the Arabic profile only (_quarto-ar.yml).

local LRM = "\u{200E}"

local function mark(el)
  if el.text:find(LRM, 1, true) then
    return nil
  end
  local text, n = el.text:gsub("(%d[%w%._%-]*)", function(token)
    -- A code starts with a digit and contains letters; plain numbers stay as they are.
    local core = token:gsub("[%.%-]+$", "")
    if core:find("%a") and (core:find("[%._]")) then
      return LRM .. core .. LRM .. token:sub(#core + 1)
    end
    return token
  end)
  if text ~= el.text then
    el.text = text
    return el
  end
end

-- The body only: metadata such as page margins (2.2cm) must stay untouched.
function Pandoc(doc)
  doc.blocks = doc.blocks:walk({ Str = mark })
  return doc
end
