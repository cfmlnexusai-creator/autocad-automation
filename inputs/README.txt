Synthetic AutoCAD acceptance samples. Extract into your project folder, run start.bat, enter a JSON path and paste the matching prompt.txt. Review the plan before approving. Compare the DWG with expected.txt. These new samples have not been executed against your application.

01_rectangle
Prompt: Draw a closed rectangular plate outline using the supplied origin, width and height. Use layer GEOMETRY. Do not add any other geometry.
Expected: One closed rectangle, corners (0,0), (200,0), (200,100), (0,100).

02_circle
Prompt: Draw a circle at the supplied center with the specified diameter. Add text D100 at (0,-70), height 8 mm. Use GEOMETRY for the circle and ANNOTATIONS for text.
Expected: One circle radius 50 and one text D100.

03_plate_with_hole
Prompt: Draw the rectangular plate outline and every circular hole using the supplied coordinates and diameters. Use GEOMETRY for the outline and HOLES for the holes.
Expected: One closed rectangle and one circle centered (80,50), radius 15.

04_four_columns
Prompt: Draw every column as a rectangle centered at its supplied X and Y coordinates, using its width and depth. Add its exact tag centered at the column center, text height 100 mm. Use S-COLUMNS and S-TAGS layers.
Expected: Four 300 x 300 rectangles and four tags C1-C4.

05_triangular_plate
Prompt: Draw one closed triangular polyline through the supplied vertices in source order. Use GEOMETRY. Do not add extra lines or shapes.
Expected: One closed polyline with three vertices.

06_mounting_plate
Prompt: Draw the plate outline and all six holes from the input. Use GEOMETRY and HOLES layers. Add overall horizontal and vertical linear dimensions outside the plate with 25 mm offset. Do not add other holes.
Expected: One rectangle, six radius-10 circles, two overall dimensions 300 and 180.

07_column_grid
Prompt: Draw all nine columns centered on their supplied coordinates with exact tags, text height 120 mm. Draw one full-span vertical grid line at each distinct X and one full-span horizontal grid line at each distinct Y, extending 500 mm beyond the outer column centers at both ends. Use S-COLUMNS, S-TAGS and S-GRID layers. Add overall dimensions between outer column centers, offset 1000 mm.
Expected: Nine rectangles, nine tags, six grid lines: vertical Y=-500 to 8500; horizontal X=-500 to 10500; dimensions 10000 and 8000.

08_equipment_layout
Prompt: Draw each equipment footprint centered at its supplied X and Y coordinates with its exact width and depth. Label each footprint with its exact tag centered inside, text height 120 mm. Use EQUIPMENT and ANNOTATIONS layers. Do not change any footprint dimensions.
Expected: Four different rectangles and four exact tags at the supplied centers.

09_bar_schedule
Prompt: Draw a generic data-driven table using every bars record in source order. Columns: Mark, Diameter, Quantity, Cut Length, Shape Code. Use top-left table origin (0,0), column width 150 mm, row height 40 mm, text height 12 mm, full grid and title BAR SCHEDULE. Preserve every source value exactly, including leading zeros. Do not draw bar shapes.
Expected: Five data rows, five columns, 25 exact source cells, five headings, title and full grid.

10_flange_plate
Prompt: Draw the outer flange circle and central bore using the supplied center and diameters. Draw all eight bolt holes at their supplied coordinates with their specified diameters. Use GEOMETRY and HOLES layers. Do not add a bolt pitch circle or other geometry.
Expected: Ten circles: outer radius 120, bore radius 50, eight holes radius 8 at the supplied coordinates.