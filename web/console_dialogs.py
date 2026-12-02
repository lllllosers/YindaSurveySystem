"""Shared Simplified Chinese message-box controls."""
from PySide6.QtWidgets import QMessageBox as QtMessageBox


class QMessageBox(QtMessageBox):
    labels = {QtMessageBox.Yes: "确认", QtMessageBox.No: "返回", QtMessageBox.Ok: "确定",
              QtMessageBox.Cancel: "取消", QtMessageBox.Close: "关闭"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.translate_buttons()

    def translate_buttons(self):
        for button, label in self.labels.items():
            control = self.button(button)
            if control:
                control.setText(label)

    @classmethod
    def show_message(cls, parent, title, body, icon, buttons, default):
        dialog = cls(icon, title, body, buttons, parent)
        if default != cls.NoButton:
            dialog.setDefaultButton(default)
        return cls.StandardButton(dialog.exec())

    @classmethod
    def question(cls, parent, title, body, buttons=QtMessageBox.Yes | QtMessageBox.No, defaultButton=QtMessageBox.No):
        return cls.show_message(parent, title, body, cls.Question, buttons, defaultButton)

    @classmethod
    def warning(cls, parent, title, body, buttons=QtMessageBox.Ok, defaultButton=QtMessageBox.NoButton):
        return cls.show_message(parent, title, body, cls.Warning, buttons, defaultButton)

    @classmethod
    def information(cls, parent, title, body, buttons=QtMessageBox.Ok, defaultButton=QtMessageBox.NoButton):
        return cls.show_message(parent, title, body, cls.Information, buttons, defaultButton)
