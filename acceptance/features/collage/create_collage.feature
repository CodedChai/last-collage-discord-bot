Feature: Creating a collage
  Someone fills in the /collage form with their Last.fm username, a period and
  a grid size, and the bot posts their top albums as one image, with their top
  tracks beside it.

  Background:
    Given the bot service with the following properties:
      | url | http://${sys:local.host}:18080 |
    And the mocked lastfm service with the following properties:
      | url | http://${sys:local.host}:18089 |
    And a collage-db database with the following properties:
      | url      | postgres://${sys:local.host}:55432/collage |
      | user     | collage                                    |
      | password | collage                                    |

  Scenario: a listener gets a collage of their top albums
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1001      |
      | displayName    | Connor    |
      | lastfmUsername | axx_happy |
      | gridSize       | "2"       |
    When the request is executed
    Then the response status code is 200
    And the response payload properties are:
      | replies[0].content         | Creating collage for axx_happy. Please wait a moment. |
      | replies[0].ephemeral       | true                                                  |
      | posts[0].embed.title       | Connor's Top 7 Days Collage                           |
      | posts[0].embed.footer      | Period: 7 Days                                        |
      | posts[0].embed.image       | attachment://collage.webp                             |
      | posts[0].attachment.format | WEBP                                                  |
      | posts[0].attachment.width  | 600                                                   |
      | posts[0].attachment.height | 600                                                   |
    And the response payload properties match:
      | posts[0].embed.description | ^\*\*Top 2 Tracks:\*\*\n1\. \[Radiohead - Idioteque\].*\(12 plays\)\n2\. \[Joni Mitchell - A Case of You\].*\(9 plays\)$ |
    And the mocked GET request to /i/u/300x300/happy-1.jpg named top-album-cover was received by lastfm

  Scenario: the bot remembers the listener's Last.fm username for next time
    Given a POST request to /collage
    And a request payload using an application/json empty content template
    And the request payload properties are:
      | discordUserId  | 1002      |
      | displayName    | Shae      |
      | lastfmUsername | axx_happy |
      | gridSize       | dynamic   |
    When the request is executed
    Then the response status code is 200
    And a selection of rows is retrieved from the user_preferences table where:
      | discord_user_id | 1002 |
    And the selection has 1 row
    And the 1st row lastfm_username column of the selection is 'axx_happy'

  Scenario: album covers the bot has already downloaded come from its cache
    Given a 1st ordered POST request to /collage
    And a request payload using an application/json empty content template for 1st ordered request
    And the request payload properties for 1st ordered request are:
      | discordUserId  | 1003       |
      | displayName    | Nate       |
      | lastfmUsername | axx_repeat |
      | gridSize       | dynamic    |
    And a 2nd ordered POST request to /collage
    And a request payload using an application/json empty content template for 2nd ordered request
    And the request payload properties for 2nd ordered request are:
      | discordUserId  | 1003       |
      | displayName    | Nate       |
      | lastfmUsername | axx_repeat |
      | gridSize       | dynamic    |
    And the 1st ordered request is executed
    When the 2nd ordered request is executed
    Then the 2nd ordered response status code is 200
    And the response payload properties for 2nd ordered response are:
      | posts[0].attachment.width  | 300 |
      | posts[0].attachment.height | 300 |
    And the mocked GET request to /i/u/300x300/repeat-1.jpg named cached-cover was received by lastfm
    And the mocked request named cached-cover was received exactly 1 time
