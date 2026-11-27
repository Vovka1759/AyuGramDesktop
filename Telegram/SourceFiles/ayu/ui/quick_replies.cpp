#include "ayu/ui/quick_replies.h"

#include "boxes/abstract_box.h"
#include "core/application.h"
#include "core/core_settings.h"
#include "data/data_peer.h"
#include "lang_auto.h"
#include "main/main_session.h"
#include "ui/layers/generic_box.h"
#include "ui/widgets/fields/input_field.h"
#include "ui/widgets/buttons.h"
#include "ui/widgets/checkbox.h"
#include "ui/widgets/labels.h"
#include "ui/widgets/scroll_area.h"
#include "window/window_session_controller.h"

#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>

#include "styles/style_ayu_styles.h"
#include "styles/style_boxes.h"
#include "styles/style_layers.h"
#include "styles/style_widgets.h"

namespace AyuUi {
namespace {

constexpr auto kMaxMessageLength = 4096;
rpl::event_stream<> Changes;

struct Replies {
	bool enabled = false;
	QStringList messages;
};

std::string PreferenceKey(not_null<PeerData*> peer) {
	return "ayu/quick-replies/"
		+ std::to_string(peer->session().userId().bare)
		+ "/" + std::to_string(peer->id.value);
}

Replies ReadReplies(not_null<PeerData*> peer) {
	const auto json = Core::App().settings().readPref<QByteArray>(
		PreferenceKey(peer));
	const auto object = QJsonDocument::fromJson(json).object();
	auto result = Replies{ .enabled = object.value(u"enabled"_q).toBool() };
	for (const auto &value : object.value(u"messages"_q).toArray()) {
		const auto text = value.toString().trimmed();
		if (!text.isEmpty() && text.size() <= kMaxMessageLength) {
			result.messages.push_back(text);
		}
	}
	return result;
}

struct ReplyFields {
	int firstRow = 0;
	std::vector<not_null<Ui::InputField*>> fields;
};

not_null<Ui::InputField*> AddReplyField(
		not_null<Ui::GenericBox*> box,
		not_null<ReplyFields*> state,
		const QString &text) {
	const auto field = box->insertRow(
		state->firstRow + int(state->fields.size()),
		object_ptr<Ui::InputField>(
			box,
			st::defaultInputField,
			Ui::InputField::Mode::MultiLine,
			tr::ayu_QuickRepliesMessage(),
			text));
	field->setMaxLength(kMaxMessageLength);
	field->setSubmitSettings(Ui::InputField::SubmitSettings::None);
	field->setMinHeight(st::ayuQuickReplyFieldMinHeight);
	field->setMaxHeight(st::ayuQuickReplyFieldMaxHeight);
	state->fields.push_back(field);
	return field;
}

void QuickRepliesBox(
		not_null<Ui::GenericBox*> box,
		not_null<PeerData*> peer) {
	const auto saved = ReadReplies(peer);
	box->setTitle(tr::ayu_QuickReplies());
	box->setWidth(st::boxWidth);
	const auto enabled = box->addRow(object_ptr<Ui::Checkbox>(
		box,
		tr::ayu_QuickRepliesEnabled(tr::now),
		saved.enabled));
	box->addRow(object_ptr<Ui::FlatLabel>(
		box,
		tr::ayu_QuickRepliesDescription(),
		st::boxLabel));
	const auto state = box->lifetime().make_state<ReplyFields>();
	state->firstRow = box->rowsCount();
	for (const auto &text : saved.messages) {
		AddReplyField(box, state, text);
	}
	if (state->fields.empty()) {
		AddReplyField(box, state, QString());
	}
	const auto add = box->addRow(object_ptr<Ui::RoundButton>(
		box,
		tr::ayu_QuickRepliesAdd(),
		st::defaultLightButton));
	add->setClickedCallback([=] {
		const auto field = AddReplyField(box, state, QString());
		field->setFocusFast();
		box->scrollToWidget(field);
	});
	box->setFocusCallback([=] { state->fields.front()->setFocusFast(); });
	box->addButton(tr::lng_settings_save(), [=] {
		auto messages = QJsonArray();
		for (const auto field : state->fields) {
			const auto text = field->getLastText().trimmed();
			if (!text.isEmpty()) {
				messages.push_back(text);
			}
		}
		const auto object = QJsonObject{
			{ u"enabled"_q, enabled->checked() },
			{ u"messages"_q, messages },
		};
		Core::App().settings().writePref<QByteArray>(
			PreferenceKey(peer),
			QJsonDocument(object).toJson(QJsonDocument::Compact));
		Changes.fire({});
		box->closeBox();
	});
	box->addButton(tr::lng_cancel(), [=] { box->closeBox(); });
}

} // namespace

void EditQuickReplies(
		not_null<Window::SessionController*> controller,
		not_null<PeerData*> peer) {
	controller->show(Box(QuickRepliesBox, peer));
}

QuickRepliesBar::QuickRepliesBar(QWidget *parent, Fn<void(QString)> send)
: RpWidget(parent)
, _send(std::move(send))
, _scroll(base::make_unique_q<Ui::ScrollArea>(this)) {
	_inner = _scroll->setOwnedWidget(
		object_ptr<Ui::RpWidget>(_scroll.get())).data();
	_scroll->show();
	hide();
	resizeToWidth(0);
	Changes.events() | rpl::on_next([=] { refresh(); }, lifetime());
}

QuickRepliesBar::~QuickRepliesBar() = default;

void QuickRepliesBar::setPeer(PeerData *peer) {
	if (_peer != peer) {
		_peer = peer;
		refresh();
		_scroll->scrollToY(0);
	}
}

void QuickRepliesBar::setAvailable(bool available) {
	if (_available != available) {
		_available = available;
		refresh();
	}
}

void QuickRepliesBar::refresh() {
	_buttons.clear();
	const auto replies = _peer ? ReadReplies(_peer) : Replies();
	if (_available && replies.enabled) {
		for (const auto &text : replies.messages) {
			auto button = base::make_unique_q<Ui::RoundButton>(
				_inner,
				rpl::single(text.simplified()),
				st::ayuQuickReplyButton);
			button->setTextTransform(Ui::RoundButtonTextTransform::NoTransform);
			button->setClickedCallback([=] { _send(text); });
			button->show();
			_buttons.push_back(std::move(button));
		}
	}
	setVisible(!_buttons.empty());
	resizeToWidth(width());
}

int QuickRepliesBar::resizeGetHeight(int width) {
	if (_buttons.empty()) {
		_inner->resize(width, 0);
		_scroll->setGeometry(0, 0, width, 0);
		return 0;
	}
	const auto gap = st::ayuQuickReplyGap;
	const auto columns = (width >= 2 * st::ayuQuickReplyMinWidth + 3 * gap
		&& _buttons.size() > 1) ? 2 : 1;
	const auto buttonWidth = std::max(0, (width - (columns + 1) * gap) / columns);
	const auto rowHeight = st::ayuQuickReplyButton.height + gap;
	for (auto i = 0; i != int(_buttons.size()); ++i) {
		_buttons[i]->setFullWidth(buttonWidth);
		_buttons[i]->moveToLeft(
			gap + (i % columns) * (buttonWidth + gap),
			gap + (i / columns) * rowHeight,
			width);
	}
	const auto rows = (int(_buttons.size()) + columns - 1) / columns;
	const auto fullHeight = gap + rows * rowHeight;
	const auto visibleHeight = gap
		+ std::min(rows, st::ayuQuickReplyVisibleRows) * rowHeight;
	_inner->resize(width, fullHeight);
	_scroll->setGeometry(0, 0, width, visibleHeight);
	return visibleHeight;
}

} // namespace AyuUi
