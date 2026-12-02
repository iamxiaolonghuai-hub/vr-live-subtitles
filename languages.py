SOURCE_LANGUAGES = {
    "ja": ("日语", "Japanese"),
    "en": ("英语", "English"),
    "zh": ("中文", "Chinese"),
    "ko": ("韩语", "Korean"),
    "fr": ("法语", "French"),
    "es": ("西班牙语", "Spanish"),
    "de": ("德语", "German"),
    "ru": ("俄语", "Russian"),
    "pt": ("葡萄牙语", "Portuguese"),
}


def language_name(code):
    return SOURCE_LANGUAGES.get(code, (code or "未识别", ""))[0]


def language_picker(accessible_name):
    from PySide6.QtWidgets import QComboBox

    picker = QComboBox()
    picker.setAccessibleName(accessible_name)
    picker.addItem("自动识别", None)
    for code, (name, _) in SOURCE_LANGUAGES.items():
        picker.addItem(name, code)
    return picker


def set_language_choice(picker, code):
    index = picker.findData(code)
    if index < 0 and code:
        picker.addItem(language_name(code), code)
        index = picker.count() - 1
    picker.setCurrentIndex(max(0, index))
