#pragma once

#include "base/unique_qptr.h"
#include "ui/rp_widget.h"

class PeerData;
namespace Window {
class SessionController;
} // namespace Window
namespace Ui {
class RoundButton;
class ScrollArea;
} // namespace Ui

namespace AyuUi {

void EditQuickReplies(
	not_null<Window::SessionController*> controller,
	not_null<PeerData*> peer);

class QuickRepliesBar final : public Ui::RpWidget {
public:
	explicit QuickRepliesBar(QWidget *parent, Fn<void(QString)> send);
	~QuickRepliesBar();
	void setPeer(PeerData *peer);
	void setAvailable(bool available);

protected:
	int resizeGetHeight(int width) override;

private:
	void refresh();
	PeerData *_peer = nullptr;
	bool _available = false;
	Fn<void(QString)> _send;
	base::unique_qptr<Ui::ScrollArea> _scroll;
	Ui::RpWidget *_inner = nullptr;
	std::vector<base::unique_qptr<Ui::RoundButton>> _buttons;

};

} // namespace AyuUi
