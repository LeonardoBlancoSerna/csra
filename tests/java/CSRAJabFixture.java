import java.awt.GridLayout;
import javax.swing.JButton;
import javax.swing.JFrame;
import javax.swing.JPasswordField;
import javax.swing.JTextField;
import javax.swing.SwingUtilities;
import javax.swing.Timer;

public final class CSRAJabFixture {
    private CSRAJabFixture() {}

    public static void main(String[] args) {
        SwingUtilities.invokeLater(() -> {
            JFrame frame = new JFrame("CSRA Java Access Bridge fixture");
            frame.setDefaultCloseOperation(JFrame.DISPOSE_ON_CLOSE);
            frame.setLayout(new GridLayout(3, 1));

            JButton button = new JButton("Fixture button");
            button.getAccessibleContext().setAccessibleName("Fixture button");
            JTextField text = new JTextField();
            text.getAccessibleContext().setAccessibleName("Fixture text");
            JPasswordField password = new JPasswordField();
            password.getAccessibleContext().setAccessibleName("Fixture password");

            frame.add(button);
            frame.add(text);
            frame.add(password);
            frame.setSize(360, 180);
            frame.setLocationRelativeTo(null);
            frame.setVisible(true);
            frame.setAlwaysOnTop(true);
            frame.toFront();
            frame.requestFocus();

            ComponentFocusSequence sequence = new ComponentFocusSequence(
                    button, text, password);
            new Timer(1200, event -> sequence.focusNext()).start();
        });
    }

    private static final class ComponentFocusSequence {
        private final java.awt.Component[] components;
        private int index;

        private ComponentFocusSequence(java.awt.Component... components) {
            this.components = components;
        }

        private void focusNext() {
            components[index].requestFocusInWindow();
            index = (index + 1) % components.length;
        }
    }
}
