# Schedules

A schedule consists of points, and each of them specifies the value from that moment on, until the next point.

| Time | Value | |
| --- | --- | --- |
| 06:00 | 24 °C | **Stays at** |
| 20:00 | 18 °C | **Stays at** |

This is 24 °C during the day and 18 °C at night, and midnight needs no point of its own, because the last point of one day continues into the next. With **Goes in a line from** instead of **Stays at**, the value changes gradually until it reaches the next point.

A schedule can repeat every day, week, month, or year, or after any other length of time, such as the 29.53 days of a lunar cycle. In a weekly schedule every day can have its own points, and the points of one day can be copied to others.

The values can be any kind of measurement, plain numbers such as a duty cycle, or simply on and off.

## A curve instead of points

A value that rises and falls smoothly, like the light over a day, would take a lot of points. For this, a schedule has the setting **Its value goes by**, where you can select a wave, which moves evenly between a lowest and a highest value, or a Bezier curve, whose shape you determine yourself.
