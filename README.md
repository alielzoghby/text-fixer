# Text Fixer

زرار عايم بيظهر جنب أي خانة كتابة (Teams، المتصفح، Outlook...). تدوس عليه → الكلام اللي في الخانة
يتحول لإنجليزي سليم (حتى لو فيه عربي) ويتبدل مكانه. **Ctrl+Z** يرجّع النص القديم.

## مرة واحدة
1. `py -m pip install -r requirements.txt`
2. مفيش سيرفر مرفوع، فشغّل سيرفر [ai-text](https://github.com/alielzoghby/ai-text) على جهازك، وحط `config.json` → `api_url` على `http://localhost:3000/api/fix-text`.
3. (بديل) عاوز Claude مباشرة من غير سيرفر: `"provider": "claude"` في `config.json` + `setx ANTHROPIC_API_KEY "sk-ant-..."`.

## التشغيل
- أيقونة **Text Fixer** على الـ Desktop وفي الـ Start Menu (اعملهم تاني بـ `py make_shortcuts.py`).
- `start.bat` — يشتغل في الخلفية، وتظهر أيقونته ✨ جنب الساعة (لو مش باينة: السهم ^).
- كليك على الأيقونة = تشغيل/إيقاف. كليك يمين = المنيو: **Enabled** · **Start with Windows** · **Tone** · **Text model** · **Image model** · **Exit**.
- **Text model** / **Image model**: الموديل اللي بيصلّح النص / بيترجم الصور. **Auto** = اللي متظبط على السيرفر؛ القايمة جاية من السيرفر (`/api/models`)، و**Refresh list** تحدّثها.
- `debug.bat` — بconsole عشان تشوف أي error (الأخطاء كمان بتظهر كإشعار من الأيقونة).
- نسخة واحدة بس بتشتغل في نفس الوقت.

## ترجمة أي حتة في الشاشة
- **Ctrl+Alt+T** (أو من أيقونة الـ tray ← Translate screen): الشاشة تغمق، اسحب مستطيل حوالين النص بأي لغة.
- الترجمة العربي تظهر مكان كل سطر فوق نسخة blur من الجزء ده.
- **Tab** يبدّل بين سطر بسطر / فقرة واحدة · **Ctrl+C** ينسخ الترجمة · **Esc** أو كليك برّه يقفل.
- الإعدادات في `config.json`: `translate_hotkey` (مثلاً `ctrl+shift+y`)، `translate_to` (`Arabic`، `English`، ...)، `translate_url`.
- الصورة بتتبعت للسيرفر ومنه لـ Gemini (free tier: جوجل ممكن تستخدمها لتحسين موديلاتها) — ما تستخدمهاش على حاجة سرية.

## ألوان الزرار
✨ جاهز · … بيصلّح · ✓ اتبدل · ✗ فشل (مفيش نص / مفيش نت / المفتاح غلط) · 📋 غيّرت الشباك قبل ما يخلص، فالنص الصح في الـ clipboard.

## الإعدادات (`config.json`)
- `provider`: `api` (السيرفر بتاعك) أو `claude`.
- **مفتاح السيرفر:** في ملف `.env` جنب `text_fixer.py` (مش بيترفع على git): `TEXT_FIXER_API_KEY=...`، ولازم يبقى نفس `API_SECRET` اللي على Vercel.
- `api_url` / `tone` (`professional` | `friendly` | `casual` | `formal`).
- `text_model` / `image_model`: الموديل المختار (`null` = Auto). `models_url` اختياري (الافتراضي جنب `api_url`).
- `model` / `effort`: بيستخدموا بس مع `claude`.

ملحوظات: بيصلّح الخانة كلها (Ctrl+A). بيتجاهل خانات الباسورد. النص بيتبعت للسيرفر (ومنه لـ OpenRouter) أو لـ Claude API.
