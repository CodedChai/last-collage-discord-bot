Feature: When a collage can't be made
  The bot tells the listener why, only them, and posts nothing to the channel.

  Background:
    Given the bot service with the following properties:
      | url | http://${sys:local.host}:18080 |
    And the mocked lastfm service with the following properties:
      | url | http://${sys:local.host}:18089 |
    And a collage-db database with the following properties:
      | url      | postgres://${sys:local.host}:55432/collage |
      | user     | collage                                    |
      | password | collage                                    |

  Scenario: a username Last.fm doesn't know is reported and not remembered
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1004      |
      | lastfmUsername | axx_ghost |
    When the request is executed
    Then the response status code is 200
    And the response payload properties are:
      | replies[1].content   | User not found. Please check the username and try again. |
      | replies[1].ephemeral | true                                                     |
      | posts                | []                                                       |
    And within 2s the user_preferences table has no rows where:
      | discord_user_id | 1004 |

  Scenario: a username that can't be a Last.fm username is refused without asking Last.fm
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1005 |
      | lastfmUsername | x    |
    When the request is executed
    Then the response status code is 200
    And the response payload properties are:
      | replies[0].content   | Last.fm username must be 2-15 characters and contain only letters, numbers, hyphens, or underscores. |
      | replies[0].ephemeral | true                                                                                                 |
      | posts                | []                                                                                                   |
    And the mocked GET request to /2.0/?api_key=test-key&format=json&method=user.getTopAlbums&user=x&period=7day named refused-lookup was not received

  Scenario: a listener with no scrobbles in the period is told to check scrobbling
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1006      |
      | lastfmUsername | axx_quiet |
    When the request is executed
    Then the response status code is 200
    And the response payload properties are:
      | replies[1].content   | No data found for that user. Please ensure scrobbling is enabled for https://last.fm |
      | replies[1].ephemeral | true                                                                                 |
      | posts                | []                                                                                   |

  Scenario: when Last.fm keeps failing the bot retries, then apologizes
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1007     |
      | lastfmUsername | axx_down |
    When the request is executed
    Then the response status code is 200
    And the response payload properties are:
      | replies[1].content   | An error occurred while creating the collage. Please try again later. |
      | replies[1].ephemeral | true                                                                  |
      | posts                | []                                                                    |
    And the mocked GET request to /2.0/?api_key=test-key&format=json&method=user.getTopAlbums&user=axx_down&period=7day named failing-lookup was received by lastfm
    And the mocked request named failing-lookup was received at least 2 times
