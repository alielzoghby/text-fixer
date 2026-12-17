# Text Fixer

زرار عايم بيظهر جنب أي خانة كتابة (Teams، المتصفح، Outlook...). تدوس عليه → الكلام اللي في الخانة
يتحول لإنجليزي سليم (حتى لو فيه عربي) ويتبدل مكانه. **Ctrl+Z** يرجّع النص القديم.

## مرة واحدة
1. `py -m pip install -r requirements.txt`
2. مفيش سيرفر مرفوع، فشغّل سيرفر [ai-text](https://github.com/alielzoghby/ai-text) على جهازك، وحط `api_url` في `settings.json` على `http://localhost:3000/api/fix-text`.
3. (بديل) عاوز Claude مباشرة من غير سيرفر: `"provider": "claude"` في `settings.json` + `setx ANTHROPIC_API_KEY "sk-ant-..."`.

## التشغيل
- أيقونة **Text Fixer** على الـ Desktop وفي الـ Start Menu (اعملهم تاني بـ `py make_shortcuts.py`).
- `start.bat` — يشتغل في الخلفية، وتظهر أيقونته ✨ جنب الساعة (لو مش باينة: السهم ^).
- كليك على الأيقونة = تشغيل/إيقاف. كليك يمين = المنيو: **Enabled** · **Start with Windows** · **Tone** · **Translate to** · **Preview before replacing** · **Settings...** · **History** · **Text model** · **Image model** · **Explain model** · **Exit**.
- **Tone ← For <app>**: Tone خاص بالبرنامج اللي كنت بتكتب فيه آخر مرة (مثلاً Teams غير Outlook). **Same as above** = الـ Tone العام.
- **Tone ← Per-app tones**: كل البرامج اللي ليها Tone خاص، تغيّره أو تشيله من هنا.
- **Version / Check for updates / Update and restart / Restart**: النسخة الحالية، وتحديث من GitHub (`git pull`) وإعادة تشغيل لوحده. البرنامج بيشيّك على التحديثات لما يفتح، ولو فيه جديد بيظهر **Update and restart** في المنيو.
- **Translate to**: لغة ترجمة الشاشة.
- **Settings...**: شباك فيه الـ Tone، واللغات، والاختصارات، وحجم الزرار، والـ Preview، و**Glossary**، و**My commands**. لو غيّرت اختصار أو حجم الزرار، البرنامج بيعيد تشغيل نفسه بعد Save.
- **Glossary**: كلمات وأسماء الموديل ميغيرهاش أبدًا (مثلاً Madar وأسماء زمايلك)، كلمة في كل سطر.
- **Preview before replacing**: النتيجة تظهر في popup تحت الزرار (**Apply** · **Copy** · **Cancel**) قبل ما تتحط مكان النص. الكلام اللي اتشال بيظهر أحمر ومشطوب، والجديد بخلفية خضرا.
- **Usage today**: كام طلب اتبعت النهارده من الجهاز ده لكل موديل، وتقريبًا كام فاضل من الحد المجاني (بيتصفّر الساعة ١٢ بالليل بتوقيت Pacific). الرقم كمان بيظهر لما توقف على الأيقونة. الحدود تقريبية وتتغير من `daily_limits`.
- **History**: آخر ١٠ تصحيحات وترجمات (في الجلسة دي بس، مش بتتحفظ على الهارد). كليك = نسخ.
- لو موديل احتياطي هو اللي رد، هيظهرلك إشعار باسمه.
- **Text model** / **Image model**: الموديل اللي بيصلّح النص / بيترجم الصور. **Auto** = اللي متظبط على السيرفر؛ القايمة جاية من السيرفر (`/api/models`)، و**Refresh list** تحدّثها.
- `debug.bat` — بconsole عشان تشوف أي error (الأخطاء كمان بتظهر كإشعار من الأيقونة).
- نسخة واحدة بس بتشتغل في نفس الوقت.

## ترجمة أي حتة في الشاشة
- **Ctrl+Alt+T** (أو من أيقونة الـ tray ← Translate screen): الشاشة تغمق، اسحب مستطيل حوالين النص بأي لغة.
- الترجمة العربي تظهر مكان كل سطر فوق نسخة blur من الجزء ده.
- **Tab** يبدّل بين سطر بسطر / فقرة واحدة · **Ctrl+C** ينسخ الترجمة · **Esc** أو كليك برّه يقفل.
- نفس الحتة بنفس اللغة والموديل تاني = الترجمة ترجع على طول من الذاكرة (من غير طلب جديد).
- الإعدادات (Settings أو `settings.json`): `translate_hotkey` (مثلاً `ctrl+shift+y`)، `translate_to` (`Arabic`، `English`، ...)، `translate_url`.
- الصورة بتتبعت للسيرفر ومنه لـ Gemini (free tier: جوجل ممكن تستخدمها لتحسين موديلاتها) — ما تستخدمهاش على حاجة سرية.

## الأوامر السريعة (كليك يمين على ✨)
- **Shorten** يختصر · **More formal** رسمي أكتر · **Friendlier** ألطف وأهدى · **Translate to Arabic** يترجم للعربي (ولو النص عربي يصحّحه ويسيبه عربي).
- كليك شمال = التصحيح العادي بالـ Tone. Ctrl+Z يرجّع النص القديم.
- **Ctrl+Alt+F** = نفس الكليك الشمال من الكيبورد، من غير ما توصل للزرار.
- **أوامرك انت** (من Settings ← My commands، كل سطر `الاسم: التعليمات`، مثلاً `Commit: Turn it into a git commit message`) بتظهر في نفس المنيو.
- **Fix and explain** (أو **Ctrl+Alt+E**): بيصحح ويوريك الغلطات تحت النتيجة (بلغة **Explain mistakes in**، الافتراضي عربي)، وبعدها تختار Apply. بيستخدم موديل أقوى من التصحيح العادي (`gemini-3.8-flash`، حده المجاني حوالي ٢٠ في اليوم)، وتغيّره من الـ tray ← **Explain model** (**Same as Text model** = نفس موديل التصحيح العادي).
- **Restore original**: يرجّع النص اللي كان قبل آخر تصحيح (حتى لو كان جزء متحدد). لو ملقاهوش، بيحطه في الـ clipboard.
- **لو حددت جزء من النص** (بالزرار أو بالاختصار أو بالأوامر): الجزء ده بس اللي بيتصلّح مكانه، والباقي زي ما هو. من غير تحديد = الخانة كلها.

## ترجمة النص المتحدد (Ctrl+Alt+Y)
- حدد أي نص في أي حتة (صفحة ويب، شات، PDF، خانة كتابة) ودوس **Ctrl+Alt+Y** (أو من الـ tray ← Translate selection).
- الترجمة بتظهر في popup جنب الماوس، بلغة **Translate to**، وفيه **Copy** و**Close**. النص الأصلي مش بيتغير، والـ clipboard بتاعك بيرجع زي ما كان.

## اقترح رد (Ctrl+Alt+R) ولخّص (Ctrl+Alt+S)
- حدد رسالة جاتلك (شات، إيميل، صفحة) ودوس **Ctrl+Alt+R** (أو من الـ tray ← Suggest a reply): بيطلعلك مسودة رد بالإنجليزي (تتغير من Settings ← **Replies in**)، بالـ Tone بتاع البرنامج اللي انت فيه.
  - اكتب في الخانة اللي تحت اللي عاوز تقوله (مثلاً "yes, after lunch") ودوس Enter أو **Regenerate**، وهيكتب الرد على أساسه.
  - الموديل مش بيألّف مواعيد أو أرقام: بيحط مكانها `[...]` تكملها انت.
  - **Copy** بيحط الرد في الـ clipboard، وبعدين تلصقه في الشات بـ Ctrl+V.
- حدد thread أو إيميل طويل ودوس **Ctrl+Alt+S** (أو من الـ tray ← Summarize selection): ملخص في نقط بالعربي (يتغير من Settings ← **Summaries in**): الفكرة الأساسية، والقرارات، والمطلوب من مين، والأسئلة المفتوحة. لحد ١٢٠٠٠ حرف.
- النص الأصلي مش بيتغير، والـ clipboard بتاعك بيرجع زي ما كان. النتايج بتظهر في **History** كمان.

## ألوان الزرار
✨ جاهز · … بيصلّح · ✓ اتبدل · ✗ فشل (مفيش نص / مفيش نت / المفتاح غلط) · 📋 غيّرت الشباك قبل ما يخلص، فالنص الصح في الـ clipboard.

## الإعدادات
اختياراتك (من الـ tray أو Settings) بتتحفظ في `settings.json`، وده git بيتجاهله، فـ **Update and restart** عمره ما يقف عليه. `config.json` فيه القيم الافتراضية المشتركة. أول مرة تشغّل النسخة دي، أي حاجة كانت متغيرة في `config.json` بتتنقل لـ `settings.json` لوحدها، و`config.json` بيرجع زي ما هو على git. أي مفتاح من اللي تحت ينفع يتحط في `settings.json`.

- `provider`: `api` (السيرفر بتاعك) أو `claude`.
- **مفتاح السيرفر:** في ملف `.env` جنب `text_fixer.py` (مش بيترفع على git): `TEXT_FIXER_API_KEY=...`، ولازم يبقى نفس `API_SECRET` اللي على Vercel.
- `api_url` / `tone` (`professional` | `friendly` | `casual` | `formal`).
- `text_model` / `image_model`: الموديل المختار (`null` = Auto). `models_url` اختياري (الافتراضي جنب `api_url`).
- `fix_hotkey` (الافتراضي `ctrl+alt+f`، و`""` يقفله) · `translate_text_hotkey` (الافتراضي `ctrl+alt+y`) · `daily_limits` (مثلاً `{"gemini-3.5-flash-lite": 500}`).
- `glossary` (مثلاً `["Madar", "Nabil"]`) · `custom_actions` (مثلاً `[{"name": "Commit", "instruction": "Turn it into a git commit message"}]`) · `explain_language` (الافتراضي `Arabic`) · `explain_model` (الافتراضي `gemini-3.8-flash`، و`null` = نفس `text_model`) · `explain_hotkey` (الافتراضي `ctrl+alt+e`).
- `reply_hotkey` (الافتراضي `ctrl+alt+r`) · `summary_hotkey` (الافتراضي `ctrl+alt+s`) · `reply_language` (الافتراضي `English`) · `summary_language` (الافتراضي `Arabic`).
- `preview` (`true`/`false`) · `app_tones` (مثلاً `{"ms-teams.exe": "friendly"}`) · `image_max_side` (أكبر طول للصورة قبل ما تتبعت، الافتراضي `2000`).
- `model` / `effort`: بيستخدموا بس مع `claude`.

ملحوظات: لما تحدد جزء من النص، الزرار بيتنقل جنب الجزء المتحدد، والضغطة بتصلّحه هو بس (حتى في خانات RichEdit زي WordPad). كليك يمين عليه ← **Translate selection (popup)** بيترجمه في popup من غير ما يغيّره. لو مفيش تحديد، الزرار بيرجع جنب الخانة وبيصلّحها كلها (Ctrl+A). السطور والسطور الفاضية بتفضل زي ما هي. الزرار مش بيظهر على صفحات الويب نفسها، بس في خانات الكتابة. بيتجاهل خانات الباسورد. النص بيتبعت للسيرفر (ومنه لـ OpenRouter) أو لـ Claude API.
