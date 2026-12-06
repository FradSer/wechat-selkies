Feature: AI reads WeChat desktop data without screenshots

  Scenario: Diagnosing the accessibility bridge
    Given the WeChat container is running
    When the agent calls the doctor tool
    Then the bridge reports the DISPLAY, D-Bus session, WeChat process and helper tools
    And it reports whether any WeChat accessibility window is exposed

  Scenario: Listing accessible WeChat windows
    Given WeChat exposes an accessibility application
    When the agent lists windows
    Then only WeChat, Weixin or 微信 windows are returned by default
    And each window has a path, role, name, states and actions

  Scenario: Reading structured text instead of pixels
    Given a WeChat window with a message list
    When the agent reads the chat or a node by path
    Then the result contains text, role, name and the node path
    And no screenshot or image data is produced

  Scenario: Finding and activating an element
    Given the agent knows a visible label such as a contact name
    When it finds elements matching that label
    Then it receives candidate paths with roles and extents
    When it clicks one candidate path
    Then the bridge uses the node's accessibility action or a coordinate click
    And it returns which method was used

  Scenario: Typing Chinese text without images
    Given a focused WeChat input element
    When the agent types Chinese text
    Then the bridge puts the text on the clipboard and sends ctrl+v
    And the input is driven by XTest, not by screenshots

  Scenario: Reporting a bridge failure
    Given the container is not running or accessibility is unavailable
    When an MCP tool calls the bridge
    Then the tool returns an error message from the bridge
    And the error is actionable without exposing credentials