tell application "System Events"
  tell process "NotificationCenter"
    set found to {}
    repeat with e in (entire contents of window 1)
      try
        if role of e is "AXButton" or subrole of e is "AXNotificationCenterBanner" or subrole of e is "AXNotificationCenterAlert" then
          set names to {}
          repeat with a in actions of e
            set end of names to (description of a)
            if (description of a) is "Allow" then
              perform a
              return "allowed"
            end if
          end repeat
          set end of found to {role of e, subrole of e, names}
        end if
      end try
    end repeat
    return found
  end tell
end tell
